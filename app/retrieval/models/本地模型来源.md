# 本地模型

| 用途 | 固定来源 | 本次使用 |
|---|---|---|
| 查询和证据块编码 | [intfloat/multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small/tree/614241f622f53c4eeff9890bdc4f31cfecc418b3)，MIT | 从本机原始 ONNX 用 ONNX Runtime 1.31.0 动态 INT8 量化，约 112.6 MiB |
| 候选重排 | [mMARCO mMiniLMv2 L12 H384](https://huggingface.co/cross-encoder/mmarco-mMiniLMv2-L12-H384-v1/tree/1427fd652930e4ba29e8149678df786c240d8825/onnx)，Apache-2.0 | 本机 AVX2 INT8 版，约 113.1 MiB |

随包文件指纹列于 SHA256.txt。Docling 版面、OCR 和表格权重由建库机现有 docling-cpu-round10 环境提供。查询端使用本目录的权重。
