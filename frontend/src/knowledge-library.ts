import type {Resource} from './types';
export type FolderScope = 'general' | 'course' | 'project';
export type KnowledgeFolder = {
  id: string;
  name: string;
  parent_id: string | null;
  scope_type: FolderScope;
  revision: number;
  path: string;
};
export type LibraryItem={id:string;kind?:string;revision:number;data:{filename:string;title:string;format:string;course_id:string|null;course_name:string|null;course_missing:boolean;size_bytes:number|null;created_at:string|null;source_type:'document'|'web';url?:string|null;chunk_count:number;truncated:boolean}};
export type PaperMetadata={
  title:string;
  authors:string[];
  year:number|null;
  venue:string|null;
  doi:string|null;
  arxiv_id:string|null;
  abstract:string|null;
};
export type PaperCitations={bibtex:string;gbt7714:string};
export type PaperEnrichment={enabled:boolean;search_enabled:boolean};
export type LibraryResult={items:LibraryItem[];total:number;all_count:number;courses:{id:string;name:string;count:number;missing:boolean}[];unclassified_count:number};
export function formatBytes(size:number|null|undefined){return typeof size!=='number'?'大小未知':size>=1048576?`${(size/1048576).toFixed(1)} MB`:`${Math.max(1,Math.round(size/1024))} KB`;}
export function uploadedDate(value:string|null|undefined){if(!value||!Number.isFinite(Date.parse(value)))return '时间未知';const date=new Date(value),today=new Date();const same=(a:Date,b:Date)=>a.getFullYear()===b.getFullYear()&&a.getMonth()===b.getMonth()&&a.getDate()===b.getDate();if(same(date,today))return '今天';const yesterday=new Date(today);yesterday.setDate(today.getDate()-1);if(same(date,yesterday))return '昨天';return `${date.getMonth()+1}月${date.getDate()}日`;}
export function courseLabel(course:Resource,all:Resource[]){const name=course.data.name||'未命名课程';if(all.filter(c=>c.data.name===name).length<2)return name;const context=[course.data.campus,course.data.location,course.data.teacher].filter(Boolean).join(' · ');return `${name} · ${context||'课程 '+(all.filter(c=>c.data.name===name).findIndex(c=>c.id===course.id)+1)}`;}
