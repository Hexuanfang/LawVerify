# Textualization Engine 0.4.0

来源为本地验证过的 Textualization Engine 0.4.0 源码。项目地址为
<https://github.com/YonghaoHe/textualization-engine>。原始核心源码的 SHA-256 如下。

| 上游文件 | SHA-256 |
| --- | --- |
| engine/__init__.py | `91447944015cec709e8aa7655f7e9d64e1e4508e7023a57fe3746911c0fc6fed` |
| engine/core.py | `03b188cbf8edc20533163f1faca46d067b435c4c432d08fd1fd554393953119a` |
| engine/orientation.py | `3c7bb797e1a574017d5675ff0dc3067188aa766c2675748a360f2a169e42706c` |
| engine/ocr_runtime.py | `87242d18322b1fe3b37ae662ca92aa001ed8c5404bd1c2a8fd47184132375ba8` |

原项目许可及声明保存在 LICENSE.txt 和 NOTICE.txt。缩减后的验收包内置 tiny 档
PP-OCRv6、文字行方向模型和文档方向模型。上游模型清单记录下载地址和 SHA-256。
LawVerify 适配器负责路径、原件坐标和审核状态，并沿用本项目的 Word 导入和聊天重建。
