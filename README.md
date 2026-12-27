<div align="center">

<img src="CrateFlow/AppIcon.png" alt="CrateFlow" width="128" />

# CrateFlow

### 面向 Serato DJ Pro 的 macOS 本地 DJ 助手

**自动转换并导入网易云 NCM 新歌，修复 BPM 与 BeatGrid，实时推荐下一首，并一键导出 U 盘曲库。**

[![Version](https://img.shields.io/badge/version-V1.2-blue.svg)](https://github.com/Lilmar999/DJ_app/releases)
[![Platform](https://img.shields.io/badge/platform-macOS%2013%2B%20%7C%20Apple%20Silicon-lightgrey.svg)](#系统要求)
[![Built with](https://img.shields.io/badge/built%20with-Objective--C%20%2B%20Python-orange.svg)](#技术栈)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](CrateFlow/LICENSE)

**[下载安装](#下载安装) · [快速开始](#快速开始) · [功能特性](#功能特性) · [常见问题](#常见问题) · [源码目录](CrateFlow/)**

简体中文

</div>

## 为什么选择 CrateFlow？

做一套演出前的歌单整理，通常要在网易云、文件管理器、Serato 和 U 盘之间来回切换：NCM 文件要手动转换，BPM 要逐首核对，变速歌曲的 BeatGrid 经常对不上拍，下一首放什么还要靠记忆翻曲库。

**CrateFlow** 把这些工作集中到一个常驻桌面的悬浮面板里：新歌下载后自动转换并热导入 Serato 的「新歌存放」Crate；Serato 关闭时在后台完成分析与 BeatGrid 校准；演出中根据当前唱盘的 BPM、调性、能量和风格实时推荐下一首。

- **全程本地运行** — 不上传音频文件或曲库，无账号、无遥测、无广告
- **新歌全自动流水线** — 监听网易云下载目录 → 转换 NCM/MP3/FLAC → 导入 Serato → 分析 → BPM 修正 → 变速 BeatGrid 校准；新歌保留在「新歌存放」Crate
- **下一首推荐** — 结合 BPM ±5、Camelot 调性、Essentia 能量/情绪/风格与 embedding 相似度，支持「BPM 递增」「同 BPM 平替」「新歌」三种模式
- **变速歌曲修复** — 识别动态变速曲目，用神经节拍模型与 1ms 瞬态校准写入 Serato 动态 BeatGrid，恒定 BPM 自动跳过
- **演出历史与反馈学习** — 自动记录每场演出的曲目、接歌与能量变化；结束演出时可填写演出名称、日期与地点，在「我的 → 最近演出」回看每一场带封面的曲目顺序、接歌细节与能量/BPM 走势，并可编辑信息或删除场次；对推荐结果点赞/点踩后会调整后续排序
- **U 盘曲库导出** — 增量导出歌曲、Crate 与 Serato 数据库，导出前检查空间，导出后自动校验

## 功能特性

| 功能 | 说明 | 默认状态 |
| --- | --- | --- |
| NCM 自动转换 | 监听网易云下载目录，将 NCM/MP3/FLAC 转为音频文件并补齐封面与标签 | 开启后自动运行 |
| Serato 自动导入 | Serato 已打开时热导入新歌 Crate；未打开时后台导入并调用「分析文件」 | 自动 |
| BPM 整理 | 低 BPM 自动倍速处理并回写标签与 Serato 数据库 | 自动 |
| 变速 BeatGrid 校准 | 检测明显变速曲目并写入动态 Serato BeatGrid，重新载入后生效 | 仅处理新歌 |
| 下一首推荐 | 同 BPM 平替 / BPM 递增 / 新歌三种模式，双击装入对侧 Deck | 自动 |
| 能量分析与校准 | Essentia 音频模型评估能量、情绪、可舞性与风格，可按耳感校准 | 后台进行 |
| 新歌发现 | 根据当前歌曲在网易云搜索相似歌曲并下载 | **默认关闭** |
| 演出历史 | 结束演出时填写名称/日期/地点；逐场回看带封面的曲目顺序、接歌细节与能量/BPM 走势，可编辑信息或删除场次 | 手动开始 |
| 演出档案 | 导出/导入演出记录、推荐学习、反馈与能量校准，换电脑可迁移 | 手动 |
| 演出前体检 | 检查缺失文件、缺少 BPM、低 BPM、能量覆盖、BeatGrid 质检与待整理新歌 | 手动 |
| U 盘曲库导出 | 写入 `Tracks`、`_Serato_/Subcrates` 与 `database V2` 并校验 | 手动 |
| 存储报告 | 统计转换前文件数量、目录大小与可删除大小 | 手动 |

### 自动整理流水线

1. **监听与转换**：监听设置的网易云下载目录，将新下载的 NCM/MP3/FLAC 转换为音频文件，写入封面与歌曲标签
2. **热导入**：Serato 已打开时只把新歌导入目标 Crate，不切换界面、不打断正在播放的歌曲
3. **后台整理**：Serato 未打开时在后台调用 Serato 自带的「分析文件」，随后完成低 BPM 转换与变速 BeatGrid 校准；新歌保留在「新歌存放」Crate，不做自动归类；结束后自动退出后台 Serato
4. **批量处理**：连续下载多首时先收集齐再统一分析，避免反复启动 Serato

### 下一首推荐

- **BPM 递增 / 同 BPM 平替 / 新歌** 三种模式，可在面板顶部切换
- 支持 D1–D4 四个 Deck，跟随 Serato 当前实时唱盘自动刷新
- 半速/倍速歌曲按换算后的实际混音 BPM 计算，支持 Camelot 调性匹配
- 能量来自 Essentia 音频模型，综合情绪、派对感、攻击性、放松度、可舞性与声学特征，不只看 BPM
- 点击推荐行的信息按钮查看完整推荐原因；右键可反馈「适合」「不适合」「以后别推荐这个衔接」
- 双击推荐行装载到当前推荐来源的对侧 Deck（D1↔D2、D3↔D4），只装载不播放；也可直接拖拽到任意 Deck

### 变速歌曲与 BeatGrid 校准

- 只处理新下载并进入自动转换批次的新歌，不扫描曲库里的旧歌
- Serato 完成原生分析后检测明显变速，使用神经节拍模型与 1ms 瞬态校准写入动态 Serato BeatGrid
- 恒定 BPM 自动跳过；支持稀疏动态标记、锚点相位对齐与长曲目分段

### 能量分析与校准

- Serato 关闭时在独立进程逐首完成 Essentia 全库能量分析，可在任务中心暂停或继续
- 分析结果持久化缓存，演出前重启应用即可直接复用，不会把模型常驻内存
- 在「我的」里可把当前选中唱盘的歌曲标为低能 / 中能 / 高能，样本足够后启用个性化校准

### 演出历史

- 开始本次演出后自动记录曲目、接歌次数、BPM 与能量变化
- 结束演出时弹出信息框，可填写本次演出名称、日期与地点（日期默认推荐当天）
- 「我的」顶部的「最近演出」面板展示场次摘要与学习进度，点击「演出历史」按钮打开历史窗口：左侧按时间列出全部场次，右侧展示能量与 BPM 走势、带封面的曲目顺序，以及每次接歌的 BPM、能量和风格变化
- 在历史窗口中可编辑任意场次的名称、日期、地点，或删除不需要的场次
- 对推荐结果的反馈会用于后续排序

### 演出档案（换电脑迁移）

- 在「我的 → 最近演出」旁点击导出按钮，将演出历史、推荐学习统计、推荐反馈与能量校准保存为单个 `.crateflow.json` 文件
- 在新电脑上点击导入按钮选择该文件：导入前自动备份当前数据，按场次去重并重新计算学习统计，重复导入不会重复计数
- 新电脑曲库路径不同时，会按歌名 / 歌手自动重新匹配本机的 Serato 曲库

### 演出前体检

- 上台前在「我的」点击体检按钮，一键检查曲库：缺失文件、缺少 BPM、低 BPM、能量分析覆盖、BeatGrid 质检、新歌存放 Crate 与待整理新歌
- 结果按「严重 / 提醒 / 通过」分级展示，并给出示例曲目

### U 盘曲库导出

- 在 U 盘写入 `Tracks`、`_Serato_/Subcrates` 和 `_Serato_/database V2`
- 导出前检查增量文件与剩余空间，导出后自动校验歌曲文件、数据库与 Crate
- Hot Cue、Beatgrid 保存在音频的 Serato 标签中，会随文件一起复制

## 下载安装

### 系统要求

- **macOS**：13 Ventura 及以上
- **芯片**：Apple Silicon（M1 / M2 / M3 / M4）
- **Serato DJ Pro**：自动点击「分析文件」等功能依赖简体中文界面
- **网易云音乐**：使用 NCM 自动转换时需要

### 下载

从 [Releases](https://github.com/Lilmar999/DJ_app/releases) 页面下载 `CrateFlow-<版本>-arm64.dmg`，打开后将 `CrateFlow.app` 拖入 `/Applications`。

> **说明**：未签名/未公证的预览包首次打开可能被 Gatekeeper 拦截，请在 Finder 中右键选择「打开」，或前往「系统设置 → 隐私与安全性」允许打开。签名状态以 Release 页面说明为准。

### 从源码构建

开发构建使用本机 Python 环境，产物输出到 `dist/`：

```bash
cd CrateFlow
./build_v2_app.sh
```

发布构建会把 Python 运行时、模型、辅助程序与源码一起打进 App，并生成 DMG：

```bash
cd CrateFlow
./build_release_app.sh
```

发布构建默认使用本机 Python 3.9 framework 和 `.venv-analysis` 依赖目录，也可以用环境变量覆盖：

| 环境变量 | 说明 |
| --- | --- |
| `CRATEFLOW_PYTHON_RUNTIME_DIR` | 可再分发的 Apple Silicon Python 3.9 运行时目录 |
| `CRATEFLOW_SITE_PACKAGES_DIR` | 已安装依赖的 `site-packages` 目录 |
| `CRATEFLOW_CODESIGN_IDENTITY` | Developer ID Application 证书，用于签名 |
| `CRATEFLOW_NOTARY_PROFILE` | `notarytool` 钥匙串配置，用于公证 |

分析环境依赖见 [`CrateFlow/requirements-analysis.txt`](CrateFlow/requirements-analysis.txt)。

### 运行测试

```bash
cd CrateFlow
python3 -m unittest discover -s tests -p "test_*.py"
```

## 快速开始

1. 打开 CrateFlow，点击右上角齿轮进入**设置**
2. CrateFlow 会自动检测 Serato App 和当前用户的 Serato 曲库（`~/Library/Application Support/Serato/Library/`），非标准安装位置可手动选择
3. 确认网易云下载目录、转换后歌曲保存目录和「新歌存放」Crate 名称
4. 按引导授予**辅助功能**和**屏幕录制**权限（每台新 Mac 都需要重新授权）
5. 「网易云新歌推荐与下载」默认关闭，需要时再在设置中主动启用
6. 开启**自动整理**开关，CrateFlow 会开始监听新下载的歌曲

## 常见问题

<details>
<summary><b>CrateFlow 会把我的歌曲或曲库上传到服务器吗？</b></summary>

不会。CrateFlow 在你的 Mac 本地运行，不包含遥测、登录、统计或崩溃上报，也不会把本地音频文件或 Serato 曲库上传到任何 CrateFlow 服务器。只有在你主动开启「网易云新歌推荐与下载」后，才会向 `music.163.com` 发送当前歌曲信息以搜索相似歌曲。详见 [PRIVACY.md](CrateFlow/PRIVACY.md)。

</details>

<details>
<summary><b>为什么需要「辅助功能」和「屏幕录制」权限？</b></summary>

CrateFlow 需要通过辅助功能自动点击 Serato 的「分析文件」、打开新歌 Crate 并导入歌曲，屏幕录制用于确认 Serato 当前界面状态。两项都授权后引导会自动继续；如果没有授权，Serato 打开时只能完成热导入，后台整理会保留队列等待重试。

</details>

<details>
<summary><b>支持英文版 Serato、Intel Mac 或 Windows 吗？</b></summary>

目前仅支持 Apple Silicon Mac（macOS 13 及以上）和简体中文界面的 Serato DJ Pro。自动点击依赖中文按钮文案，其他语言界面或平台暂未支持。

</details>

<details>
<summary><b>为什么提示「无法验证开发者」或应用打不开？</b></summary>

未签名/未公证的预览包会被 Gatekeeper 拦截。在 Finder 中右键点击 `CrateFlow.app` 选择「打开」，或前往「系统设置 → 隐私与安全性」点击「仍要打开」。已签名并公证的版本可在 Release 页面直接下载使用。

</details>

<details>
<summary><b>我的数据和设置保存在哪里？如何彻底删除？</b></summary>

打包版本的配置、状态、日志、数据库备份、封面缓存与下载文件保存在：

```text
~/Library/Application Support/CrateFlow/
```

退出 CrateFlow 并删除应用后，删除该目录即可清除全部本地数据。CrateFlow 不会删除 Serato 曲库中的 MP3 文件。

</details>

<details>
<summary><b>CrateFlow 和 Serato、网易云音乐是什么关系？</b></summary>

CrateFlow 与 Serato、Pioneer DJ、网易云音乐及其关联公司无关，是独立开发的第三方工具。Serato 和网易云音乐是各自独立的产品，受其自身服务条款约束。启用网易云下载时，请只下载你有权使用的内容，并遵守相关服务条款。

</details>

<details>
<summary><b>换了一台电脑，之前的演出记录怎么迁移？</b></summary>

在旧电脑的「我的 → 最近演出」旁点击导出按钮，保存一个演出档案文件（`.crateflow.json`）；在新电脑上打开 CrateFlow 后点击导入按钮选择该文件即可。档案包含演出历史、推荐学习统计、推荐反馈和能量校准，不包含歌曲文件；导入前会自动备份新电脑上的当前数据，重复导入不会重复计数。

</details>

<details>
<summary><b>仓库里包含歌曲文件或模型权重吗？</b></summary>

不包含。仓库只包含源码、构建脚本、图标与文档；个人曲库、播放历史、歌曲文件、日志、数据库备份、模型权重和 Python 运行时都不会提交到 Git。

</details>

## 技术栈

**Objective-C（AppKit）· Python 3.9 · SQLite · Essentia · Beat This! · PyTorch · librosa · NumPy / SciPy**

- 原生悬浮面板与全部 UI、权限检查、进程管理：Objective-C / AppKit
- 音频转换、Serato 数据库读写、推荐引擎、能量分析、BeatGrid 校准：Python
- 模型与第三方组件来源见 [THIRD_PARTY_NOTICES.md](CrateFlow/THIRD_PARTY_NOTICES.md)

> 注意：Essentia 库采用 AGPL-3.0-only，MTG 预训练模型权重采用 CC BY-NC-SA 4.0（非商业用途），商用分发前请阅读第三方声明。

## 贡献

欢迎提交 Issue 反馈问题和建议。提交代码前请先运行测试：

```bash
cd CrateFlow
python3 -m unittest discover -s tests -p "test_*.py"
```

代码与构建说明可参考 [`CrateFlow/AGENTS.md`](CrateFlow/AGENTS.md)。

## License

[MIT](CrateFlow/LICENSE) © Lilmar999

第三方项目与模型许可证见 [THIRD_PARTY_NOTICES.md](CrateFlow/THIRD_PARTY_NOTICES.md)。
