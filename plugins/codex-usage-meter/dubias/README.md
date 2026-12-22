# Dubias 离线组件

- [lmfpd 0.4.0](https://pypi.org/project/lmfpd/0.4.0/) 为原版纯 Python wheel，使用其中的挑战生成、数字解析和本地评分功能。
- [Ikaleio/dubias](https://github.com/Ikaleio/dubias/tree/32eb2a4ab5052ee648ec32db6a07c2b5c35c7a11) 的 `shared_detector.bin` 保持原样。随附 [MIT 许可证](LICENSE)。
- `unified_bank.json` 由同版本原文件精简而来，保留 `built_at` 和原始模型顺序，每项只取 `id`、`display_name`、`family`、`family_name`、`response_count`。源文件 SHA-256 为 `20bc18a3f1299ec75e4889fc44170329fed5e6184c9360efba1d43d39ecf4353`。SDK 本地评分仅使用这些元数据和检测器。

更新时同步核对 `fingerprint.py` 中的 SHA-256 和 SDK 数据兼容性。运行时不在线下载或更新参考数据。
