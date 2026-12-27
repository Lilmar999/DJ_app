# CrateFlow

CrateFlow 是一个面向 Serato DJ Pro 用户的 macOS 本地 DJ 助手，重点解决：

- 网易云 NCM 文件自动转换并导入 Serato
- BPM 整理和 Serato Crate 归类
- 变速歌曲识别、BPM 与 BeatGrid 辅助修复
- 下一首推荐、能量/风格排序和本次演出记录
- U 盘曲库导出

## 系统要求

- Apple Silicon Mac（M1/M2/M3/M4）
- macOS 13 或更高版本
- Serato DJ Pro
- 网易云音乐（使用 NCM 自动转换时）

自动点击 Serato 的功能依赖简体中文 Serato 界面，并且需要用户为 CrateFlow
授予“辅助功能”和“屏幕录制”权限。Serato 已打开时只导入新歌；Serato 关闭时
可完成后台整理流程。

## 安装

从 GitHub Releases 下载 `CrateFlow-<version>-arm64.dmg`，打开后将
`CrateFlow.app` 拖到 `/Applications`。

签名状态以 Release 页面为准。未签名预览包可能需要用户在 Finder 中右键
选择“打开”，或在首次提示时前往“系统设置 → 隐私与安全性”允许打开。

## 首次使用

1. 打开 CrateFlow，点击右上角齿轮进入设置。
2. CrateFlow 会自动检测 Serato App 和当前 macOS 用户的 Serato 曲库
   （`~/Library/Application Support/Serato/Library/`）；非标准安装位置可手动选择。
3. 确认网易云下载目录、转换后歌曲保存目录和“新歌存放” Crate 名称。
4. 按引导授予“辅助功能”和“屏幕录制”。
5. “网易云新歌推荐与下载”默认关闭，需要时再在设置中主动启用。
6. 开启自动整理开关即可监听新下载的歌曲。

CrateFlow 不包含任何歌曲文件。启用网易云新歌下载时，请只下载你有权使用的
内容，并遵守相关服务条款。

## 本地数据

发布版将配置与状态保存在：

```text
~/Library/Application Support/CrateFlow/
```

个人曲库、播放历史、歌曲文件、日志和数据库备份不会被打进 Release 包。
详见 [PRIVACY.md](PRIVACY.md)。

## 从源码构建

开发构建用本机工作区中的 Python 环境：

```bash
./build_v2_app.sh
```

发布构建会把 Python、模型、辅助程序和源码复制进 App，并生成带
`Applications` 快捷链接的 DMG：

```bash
./build_release_app.sh
```

发布构建默认使用本机 Python 3.9 framework 和 `.venv-analysis` 依赖目录；
也可以用 `CRATEFLOW_PYTHON_RUNTIME_DIR`、`CRATEFLOW_SITE_PACKAGES_DIR` 指向
可再分发的 Apple Silicon Python 3.9 运行时和已安装依赖。

如果已安装 Developer ID Application 证书和公证 profile：

```bash
export CRATEFLOW_CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)"
export CRATEFLOW_NOTARY_PROFILE="your-notarytool-keychain-profile"
./build_release_app.sh
```

未设置证书时，脚本会构建 ad-hoc 签名的预览包；普通用户下载后可能遇到
Gatekeeper 拦截。

## License

[MIT](LICENSE)。第三方项目和模型来源见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
