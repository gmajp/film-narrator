# 安全政策 (Security Policy)

## 支持的版本
| 版本 | 支持 |
|---|---|
| main | ✅ |

## 报告漏洞
请**不要**开公开 Issue。通过 GitHub 私有安全通告报告：
https://github.com/gmajp/film-narrator/security/advisories/new

我们会在 72 小时内确认。

## 本项目的安全边界
- 服务仅绑定 `127.0.0.1`，不对外网暴露。
- API 密钥经 `core/secrets.py` 从仓库外 `~/.film-narrator/config.toml`（或进程环境变量）读取，**绝不入库**；
  `pre-commit` 钩子会在提交前拦截疑似密钥/PII/绝对路径。
- 第三方 OCR 作为独立子进程运行，端口仅本机可达。
