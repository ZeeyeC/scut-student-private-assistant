课间2.7新增组件：MarkItDown(MIT)、Qdrant Client(Apache-2.0)、FastEmbed(Apache-2.0)、ONNX Runtime(MIT)、Tokenizers(Apache-2.0)、Magika(Apache-2.0)。锁定版本见backend/uv.lock。FastEmbed模型BAAI/bge-small-zh-v1.5按需下载，不在App中包含权重，模型许可MIT。组件代码/模型许可分别保留。
https://github.com/microsoft/markitdown
https://github.com/qdrant/qdrant-client
https://github.com/qdrant/fastembed
https://github.com/microsoft/onnxruntime
https://github.com/huggingface/tokenizers
https://github.com/google/magika
https://huggingface.co/BAAI/bge-small-zh-v1.5

2.9.2新增助手Markdown与公式：@assistant-ui/react-markdown0.14.24（MIT）、react-markdown10.1.0（MIT）、remark-gfm4.0.1（MIT）、remark-math6.0.0/rehype-katex7.0.1（共用上游MIT许可）、KaTeX0.19.1（MIT，含本地字体与样式）。固定依赖见frontend/package-lock.json；KaTeX传递依赖统一覆盖至0.19.1。对应许可文件随本目录打包。
https://github.com/assistant-ui/assistant-ui
https://github.com/remarkjs/react-markdown
https://github.com/remarkjs/remark-gfm
https://github.com/remarkjs/remark-math
https://github.com/KaTeX/KaTeX

网页正文提取使用 Trafilatura（Apache-2.0）。锁定版本及其许可证见随冻结后端打包的 Python 分发元数据。
https://github.com/adbar/trafilatura
