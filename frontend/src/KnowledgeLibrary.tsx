import {useEffect,useRef,useState} from 'react';
import {useQuery,useQueryClient} from '@tanstack/react-query';
import {Folder,Plus,Search,Link as LinkIcon} from 'lucide-react';
import {api} from './api';
import type {Resource} from './types';
import {DetailPanel} from './layout/DetailPanel';
import {CampusBrowserToggle} from './components/CampusBrowserToggle';
import {LibraryFileList} from './LibraryFileList';
import {KnowledgeUpload} from './KnowledgeUpload';
import {courseLabel,formatBytes,type FolderScope,type KnowledgeFolder,type LibraryResult,type PaperCitations,type PaperMetadata} from './knowledge-library';
import './knowledge-library.css';

const folderLabels: Record<FolderScope,string>={general:'文件夹',course:'课程',project:'课题'};
type FolderEditor = {id?: string; revision?: number; name: string; parent_id: string; scope_type: FolderScope};
type LibrarySourceDetail = Resource & {
 folder_id?:string|null;
 metadata_pending?:boolean;
 citations?:PaperCitations;
 data:Resource['data'] & {doc_type?:'material'|'paper'|'homework';paper_metadata?:PaperMetadata};
};

function FolderTree({folders,parent=null,depth=0,selected,onSelect}:{
 folders:KnowledgeFolder[]; parent?:string|null; depth?:number; selected:string; onSelect:(id:string)=>void;
}){
 const children=folders.filter(folder=>folder.parent_id===parent);
 if(!children.length)return null;
 return <ul className="kb-folder-tree" style={{paddingInlineStart:depth<5?14:0}}>{children.map(folder=><li key={folder.id}>
   <button type="button" className="kb-chip" aria-pressed={selected===folder.id}
     onClick={()=>onSelect(folder.id)}><Folder size={14}/>{folder.name}<small>{folderLabels[folder.scope_type]}</small></button>
   <FolderTree folders={folders} parent={folder.id} depth={depth+1} selected={selected} onSelect={onSelect}/>
 </li>)}</ul>;
}

export function KnowledgeLibrary({onUseSource,onUseFolder,courseId}:{onUseSource:(id:string)=>void;onUseFolder:(id:string)=>void;courseId?:string}){
 const q=useQueryClient(),[course,setCourse]=useState(courseId||''),[query,setQuery]=useState(''),[sort,setSort]=useState('newest'),[offset,setOffset]=useState(0),[selected,setSelected]=useState(''),[upload,setUpload]=useState(false),[extras,setExtras]=useState(false);
 const [classification,setClassification]=useState(''),[busy,setBusy]=useState(false),[status,setStatus]=useState(''),[error,setError]=useState(''),[url,setUrl]=useState(''),[bodyQuery,setBodyQuery]=useState(''),[hits,setHits]=useState<any>(null);
 const searchGeneration=useRef(0);
 const [folderId,setFolderId]=useState(''),[folderEditor,setFolderEditor]=useState<FolderEditor|null>(null);
 const [folderType,setFolderType]=useState<FolderScope|''>('');
 const [folderAssignment,setFolderAssignment]=useState('');
 const keys=useRef(new Map<string,string>());const operationKey=(signature:string)=>{if(!keys.current.has(signature))keys.current.set(signature,crypto.randomUUID());return keys.current.get(signature)!;};
 const params=new URLSearchParams({query,sort,offset:String(offset),limit:'50'});if(course==='unclassified')params.set('unclassified','true');else if(course)params.set('course_id',course);
 if(folderId)params.set('folder_id',folderId);
 const library=useQuery({queryKey:['knowledge','library',course,folderId,query,sort,offset],queryFn:({signal})=>api<LibraryResult>('/knowledge/library?'+params,{signal})});
 const folderQuery=useQuery({queryKey:['knowledge','folders'],queryFn:({signal})=>api<KnowledgeFolder[]>('/knowledge/folders',{signal})});
 const folders=folderQuery.data??[], selectedFolder=folders.find(folder=>folder.id===folderId);
 const visibleFolderIds=new Set<string>();
 if(folderType){
  const byId=new Map(folders.map(folder=>[folder.id,folder]));
  for(const folder of folders){
   if(folder.scope_type!==folderType)continue;
   for(let node:KnowledgeFolder|undefined=folder;node&&!visibleFolderIds.has(node.id);node=node.parent_id?byId.get(node.parent_id):undefined){
    visibleFolderIds.add(node.id);
   }
  }
 }
 const courses=useQuery({queryKey:['courses'],queryFn:()=>api<Resource[]>('/courses')});
 const detail=useQuery({queryKey:['knowledge','detail',selected],enabled:!!selected,queryFn:({signal})=>api<LibrarySourceDetail>('/knowledge/sources/'+selected,{signal}),refetchInterval:q=>q.state.data?.metadata_pending?1000:false});
 const paper=detail.data?.data.doc_type==='paper'?detail.data.data.paper_metadata:undefined;
 const citations=paper?detail.data?.citations:undefined;
 useEffect(()=>{setClassification(detail.data?.data.course_id||'');},[detail.data?.id,detail.data?.revision,selected]);
 useEffect(()=>{setFolderAssignment(detail.data?.folder_id??'');},[detail.data?.id,detail.data?.revision,detail.data?.folder_id,selected]);
 useEffect(()=>{setStatus('');setError('');},[selected]);
 useEffect(()=>{setOffset(0);searchGeneration.current++;setHits(null);},[course,folderId,query,sort]);
 useEffect(()=>{if(folderQuery.data&&folderId&&!selectedFolder)setFolderId('');},[folderQuery.data,folderId,selectedFolder]);
 useEffect(()=>{searchGeneration.current++;setHits(null);},[bodyQuery]);
 useEffect(()=>()=>{searchGeneration.current++;},[]);
 useEffect(()=>{if(library.data&&offset>=library.data.total&&offset>0)setOffset(Math.max(0,Math.floor((library.data.total-1)/50)*50));},[library.data?.total,offset]);
 useEffect(()=>{if(courseId!==undefined)setCourse(courseId);},[courseId]);
 const refresh=async()=>{searchGeneration.current++;setHits(null);await q.invalidateQueries({queryKey:['knowledge']});await q.invalidateQueries({queryKey:['knowledge-sources']});};
 async function copyCitation(text:string,label:string){
  setStatus('');setError('');
  try{await navigator.clipboard.writeText(text);setStatus(`已复制 ${label}`);}
  catch{setError(`无法复制 ${label}`);}
 }
 async function classify(){if(!detail.data||busy)return;const source=detail.data;const signature=`class:${source.id}:${source.revision}:${classification}`;setBusy(true);setError('');try{await api('/knowledge/sources/'+source.id+'/course',{method:'PATCH',headers:{'Idempotency-Key':operationKey(signature)},body:JSON.stringify({revision:source.revision,course_id:classification||null})});await refresh();keys.current.delete(signature);setStatus('分类已更新');}catch(e){setError(String(e));}finally{setBusy(false);}}
 async function remove(){if(!detail.data||busy||!window.confirm(`确认删除资料「${detail.data.data.filename}」？`))return;const source=detail.data;setBusy(true);setError('');try{await api('/knowledge/sources/'+source.id,{method:'DELETE',headers:{'Idempotency-Key':operationKey(`delete:${source.id}:${source.revision}`)},body:JSON.stringify({revision:source.revision})});setSelected('');await refresh();}catch(e){setError(String(e));}finally{setBusy(false);}}
 async function saveWeb(){const clean=url.trim();if(!clean||busy)return;setBusy(true);setError('');try{await api('/knowledge/web',{method:'POST',headers:{'Idempotency-Key':operationKey(`web:${clean}:${course}`)},body:JSON.stringify({url:clean,course_id:course&&course!=='unclassified'?course:null})});keys.current.delete(`web:${clean}:${course}`);setUrl('');await refresh();setStatus('网页资料已保存');}catch(e){setError(String(e));}finally{setBusy(false);}}
 async function writeFolder(path:string,method:string,body:object){
  const serialized=JSON.stringify(body), signature=`${method}:${path}:${serialized}`;
  setBusy(true);setError('');setStatus('');
  try{
   const result=await api<{id?:string}>(path,{method,body:serialized,headers:{'Idempotency-Key':operationKey(signature)}});
   keys.current.delete(signature);
   if(method==='DELETE'){setFolderId('');setFolderEditor(null);}
   await refresh();
   if(folderEditor&&(method==='POST'||method==='PATCH'&&path.startsWith('/knowledge/folders/'))){
    if(result.id)setFolderId(result.id);
    setFolderEditor(null);
   }
   setStatus(method==='DELETE'?'文件夹已删除，资料已保留':'文件夹设置已保存');
  }catch(error){setError(String(error));}finally{setBusy(false);}
 }
 const editableParents=folderEditor?.id ? folders.filter(folder=>{
  let parent:string|null=folder.id;
  while(parent){
   if(parent===folderEditor.id)return false;
   parent=folders.find(ancestor=>ancestor.id===parent)?.parent_id??null;
  }
  return true;
 }) : folders;
 return <section className="knowledge-library" aria-label="课程资料库">
 <header className="kb-heading"><div><h1>课程资料</h1><p className="kb-subtitle">{course==='unclassified'?'未分类':course?library.data?.courses.find(c=>c.id===course)?.name||'课程资料':'全部文件'} · {library.data?.total??0} 份</p></div><div className="kb-heading-actions"><CampusBrowserToggle/><button className="kb-button kb-primary" type="button" onClick={()=>setUpload(true)}><Plus size={16}/>上传资料</button></div></header>
 <div className="kb-courses" aria-label="按课程筛选"><button className="kb-chip" type="button" aria-pressed={!course} onClick={()=>setCourse('')}>全部 <small>{library.data?.all_count??0}</small></button>{library.data?.courses.map((c,i)=><button type="button" className="kb-chip" key={c.id} aria-pressed={course===c.id} onClick={()=>setCourse(c.id)}>{c.name}{library.data!.courses.filter(v=>v.name===c.name).length>1?` · ${i+1}`:''} <small>{c.count}</small></button>)}<button type="button" className="kb-chip" aria-pressed={course==='unclassified'} onClick={()=>setCourse('unclassified')}>未分类 <small>{library.data?.unclassified_count??0}</small></button></div>
 <details className="kb-folders">
  <summary>文件夹{selectedFolder&&` · ${selectedFolder.path}`}</summary>
  {folderQuery.error&&<p role="alert">读取文件夹失败 <button type="button" className="kb-link" onClick={()=>void folderQuery.refetch()}>重试</button></p>}
  {folders.length>0&&<select aria-label="筛选文件夹类型" value={folderType}
   onChange={event=>setFolderType(event.target.value as FolderScope|'')}>
   <option value="">所有类型</option>{Object.entries(folderLabels).map(([key,label])=><option key={key} value={key}>{label}</option>)}
  </select>}
  <button type="button" className="kb-chip" aria-pressed={!folderId} onClick={()=>setFolderId('')}>所有文件夹</button>
  <FolderTree folders={folderType?folders.filter(folder=>visibleFolderIds.has(folder.id)):folders} selected={folderId} onSelect={setFolderId}/>
  <div className="kb-actions">
   <button type="button" className="kb-button" disabled={busy} onClick={()=>setFolderEditor({name:'',parent_id:folderId,scope_type:'general'})}>新建文件夹</button>
   {selectedFolder&&<>
    <button type="button" className="kb-button kb-primary" disabled={busy} onClick={()=>onUseFolder(selectedFolder.id)}>用这个文件夹提问</button>
    <button type="button" className="kb-button" disabled={busy} onClick={()=>setFolderEditor({...selectedFolder,parent_id:selectedFolder.parent_id??''})}>编辑文件夹</button>
    <button type="button" className="kb-link kb-delete" disabled={busy} onClick={()=>{
     if(window.confirm(`删除「${selectedFolder.name}」及其子文件夹？其中的资料会保留。`)){
      void writeFolder('/knowledge/folders/'+selectedFolder.id,'DELETE',{revision:selectedFolder.revision});
     }
    }}>删除文件夹</button>
   </>}
  </div>
  {folderEditor&&<form className="kb-folder-form" onSubmit={event=>{
   event.preventDefault();
   const {id,revision,name,parent_id,scope_type}=folderEditor;
   void writeFolder(id?'/knowledge/folders/'+id:'/knowledge/folders',id?'PATCH':'POST',
    {name,parent_id:parent_id||null,scope_type,...(id?{revision}:{})});
  }}>
   <label>文件夹名称<input required maxLength={80} value={folderEditor.name} onChange={event=>setFolderEditor({...folderEditor,name:event.target.value})}/></label>
   <label>上级文件夹<select aria-label="上级文件夹" value={folderEditor.parent_id} onChange={event=>setFolderEditor({...folderEditor,parent_id:event.target.value})}>
    <option value="">顶层</option>{editableParents.map(folder=><option key={folder.id} value={folder.id}>{folder.path}</option>)}
   </select></label>
   <label>文件夹类型<select aria-label="文件夹类型" value={folderEditor.scope_type} onChange={event=>setFolderEditor({...folderEditor,scope_type:event.target.value as FolderScope})}>
    {Object.entries(folderLabels).map(([key,label])=><option key={key} value={key}>{label}</option>)}
   </select></label>
   <button type="submit" className="kb-button kb-primary" disabled={busy||!folderEditor.name.trim()}>保存文件夹</button>
   <button type="button" className="kb-button" disabled={busy} onClick={()=>setFolderEditor(null)}>取消</button>
  </form>}
 </details>
 <div className="kb-toolbar"><label className="kb-search"><Search size={16}/><input aria-label="搜索文件名" placeholder="搜索文件名" value={query} onChange={e=>setQuery(e.target.value)}/></label><select className="kb-sort" aria-label="文件排序" value={sort} onChange={e=>setSort(e.target.value)}><option value="newest">最近上传</option><option value="name">文件名称</option></select></div>
 {library.isPending?<p role="status">正在读取资料…</p>:library.error?<p role="alert">{String(library.error)} <button type="button" className="kb-link" onClick={()=>void library.refetch()}>重试</button></p>:<LibraryFileList items={library.data?.items??[]} onOpen={id=>{setSelected(id);setStatus('');setError('');}}/>}
 {!!library.data&&library.data.total>50&&<div className="kb-pagination"><button className="kb-button" type="button" disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-50))}>上一页</button><span>{offset+1}–{Math.min(offset+50,library.data.total)} / {library.data.total}</span><button className="kb-button" type="button" disabled={offset+50>=library.data.total} onClick={()=>setOffset(offset+50)}>下一页</button></div>}
 <details className="kb-extras" open={extras} onToggle={e=>setExtras(e.currentTarget.open)}><summary>网页资料与正文检索</summary><form onSubmit={e=>{e.preventDefault();void saveWeb();}}><label>保存公开网页<input type="url" value={url} onChange={e=>setUrl(e.target.value)} placeholder="https://..."/></label><button className="kb-button" disabled={busy||!url.trim()}><LinkIcon size={15}/>保存网页</button></form><form onSubmit={async e=>{e.preventDefault();setError('');const generation=++searchGeneration.current;try{const response=await api('/knowledge/search',{method:'POST',body:JSON.stringify({query:bodyQuery,...(folderId?{folder_id:folderId}:{}),...(course==='unclassified'?{unclassified:true}:course?{course_id:course}:{})})});if(searchGeneration.current===generation)setHits(response);}catch(err){if(searchGeneration.current===generation)setError(String(err));}}}><label>检索资料正文<input value={bodyQuery} onChange={e=>setBodyQuery(e.target.value)} placeholder="输入关键词或问题"/></label><button className="kb-button" disabled={!bodyQuery.trim()}>检索正文</button></form>{hits&&<div aria-live="polite"><p className="kb-subtitle">{hits.mode==='keyword'?'关键词检索':'语义与关键词检索'} · {hits.items.length} 条</p>{hits.items.map((h:any,i:number)=><p className="kb-hit" key={i}><button className="kb-link" type="button" onClick={()=>setSelected(h.source_id)}>{h.title}</button> · {h.location}<br/>{h.text}</p>)}</div>}</details>
 {(error||status)&&!selected&&<p role={error?'alert':'status'} className="kb-status">{error||status}</p>}
 <DetailPanel className="knowledge-detail" open={!!selected} title="文件详情" onClose={()=>{if(!busy)setSelected('');}}><div className="kb-detailbody">{detail.isPending?<p role="status">正在读取文件…</p>:detail.error?<p role="alert">{String(detail.error)}</p>:detail.data&&<>
 <div className="kb-name">{detail.data.data.filename}</div><p className="kb-subtitle">{String(detail.data.data.format).toUpperCase()} · {formatBytes(library.data?.items.find(i=>i.id===selected)?.data.size_bytes)}</p>
 {paper&&<section aria-label="论文信息">
 {paper.title!==detail.data.data.filename&&<h3>{paper.title}</h3>}
 {[paper.authors.join('、'),paper.venue,paper.year].some(Boolean)&&<p>{[paper.authors.join('、'),paper.venue,paper.year].filter(Boolean).join(' · ')}</p>}
 {paper.doi&&<p>DOI {paper.doi}</p>}{paper.arxiv_id&&<p>arXiv {paper.arxiv_id}</p>}
 {paper.abstract&&<p>{paper.abstract}</p>}
 </section>}
 {citations&&<div className="kb-actions">
  <button type="button" className="kb-button" onClick={()=>void copyCitation(citations.bibtex,'BibTeX')}>复制 BibTeX</button>
  <button type="button" className="kb-button" onClick={()=>void copyCitation(citations.gbt7714,'GB/T 7714')}>复制 GB/T 7714</button>
 </div>}
 <label className="kb-field">所属课程<select aria-label="所属课程" value={classification} disabled={busy} onChange={e=>setClassification(e.target.value)}><option value="">未分类</option>{classification&&!courses.data?.some(c=>c.id===classification)&&<option value={classification}>原课程已移除</option>}{courses.data?.map(c=><option key={c.id} value={c.id}>{courseLabel(c,courses.data??[])}</option>)}</select></label>
 {folders.length>0&&<div className="kb-field"><label>所属文件夹<select aria-label="所属文件夹" value={folderAssignment} disabled={busy}
  onChange={event=>setFolderAssignment(event.target.value)}>
  <option value="">无文件夹</option>{folders.map(folder=><option key={folder.id} value={folder.id}>{folder.path}</option>)}
 </select></label><button type="button" className="kb-button" disabled={busy||folderAssignment===(detail.data.folder_id??'')}
  onClick={()=>{if(detail.data)void writeFolder('/knowledge/sources/'+detail.data.id+'/folder','PATCH',
   {revision:detail.data.revision,folder_id:folderAssignment||null});}}>保存文件夹归属</button></div>}
 {detail.data.data.url&&<p className="kb-source-url">{detail.data.data.url}</p>}<div className="kb-document">{(detail.data.data.chunks??[]).slice(0,6).map((c:any)=><div key={c.id}><p className="kb-location">原文片段 · {c.location}</p><p>{c.text}</p></div>)}</div>{detail.data.data.truncated&&<p className="kb-subtitle">资料较长，当前保存内容已截断。</p>}
 <div className="kb-actions"><button type="button" className="kb-button kb-primary" disabled={busy} onClick={()=>onUseSource(selected)}>用这份资料提问</button><button type="button" className="kb-button" disabled={busy} onClick={()=>void classify()}>保存分类</button></div><button className="kb-link kb-delete" type="button" disabled={busy} onClick={()=>void remove()}>删除资料</button>
 {error&&<p role="alert">{error} <button className="kb-link" type="button" onClick={()=>void detail.refetch()}>刷新文件</button></p>}{status&&<p role="status" className="kb-status">{status}</p>}</>}</div></DetailPanel>
 {upload&&<KnowledgeUpload open onClose={()=>setUpload(false)} courses={courses.data??[]} initialCourse={course!=='unclassified'&&courses.data?.some(c=>c.id===course)?course:''}/>}
 </section>;
}
