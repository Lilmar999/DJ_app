# CrateFlow 音乐能量、情绪与子流派模型调研

调研日期：2026-12-25。Star 数与许可证来自 GitHub/Hugging Face/Zenodo 官方仓库或模型记录；无法直接核实的大小或条款会明确标注“未核实”。

## 结论

1. **没有找到一个开箱即用、许可证宽松、又能准确输出 DJ 语境“能量 0–100”和 `glo / pluggnb / trap / drill` 等细分风格的单一模型。** 现有模型通常输出“流派标签、情绪标签、arousal/valence、embedding 或声音事件”，仍需 CrateFlow 做组合与校准。
2. **技术能力最贴近音乐分类的是 MTG/Essentia 组合**：Discogs-EffNet + 400/519 个子流派 + MTG-Jamendo 56 个 mood/theme + DEAM/emoMusic/MuSE arousal-valence + engagement/danceability。但官方 400/519 标签清单里**没有 `pluggnb`、`murder`、`drill`**，目前不能把它当作能直接输出这三种细分风格的现成分类器。缺点是模型权重为 **CC BY-NC-SA 4.0**，Essentia 库为 **AGPL-3.0**，不能当作无约束商业方案直接打包。
3. **许可证最稳妥的是 Microsoft CLAP 或 LAION CLAP**。它们可用自然语言 prompt 做零样本判断，但对 prompt 和阈值敏感，权重也更大（约 690 MB–2.35 GB）。
4. **MERT-v1-95M 更适合作为未来的音乐 embedding 底座**，但本身不是能量/风格分类器；要用它必须另训分类头，权重还是 **CC BY-NC 4.0**。
5. **PANNs、AST、PaSST、YAMNet 主要面向 AudioSet 声音事件分类**，不是音乐子流派/现场能量模型。它们不应替代上面的专用音乐模型。
6. **没有核实到 Spotify、Apple、Deezer、Pandora、网易云音乐公开了其生产环境使用的能量、情绪或子流派模型。** 这些平台的生产模型大概率是闭源的；开放式 GitHub 项目多是工具、研究数据或代码，而不是可直接复用的模型权重。

## 核心模型对比

下表的 Apple Silicon 结论基于官方参数规模、输入长度和推理依赖判断，**不是本轮实测帧率**；正式选定前应在目标 M1/M2 机器上跑一次 15 秒与 30 秒音频基准。

| 项目 / 模型 | 官方来源与 Stars | 许可证 | 权重规模 | 训练数据与输出 | Apple Silicon 可行性 |
|---|---|---:|---:|---|---|
| **MTG Essentia + Discogs-EffNet** | [MTG/essentia](https://github.com/MTG/essentia)（3,869 stars）；模型目录 [essentia-models](https://github.com/MTG/essentia-models)（5 stars） | 库：AGPL-3.0；MTG 模型权重：**CC BY-NC-SA 4.0** | `discogs-effnet-bs64-1.pb` **18.4 MB** | Discogs 元数据标注的内部曲库；输出 400 个 Discogs 风格与 embedding；16 kHz | 可本地运行。小模型适合批量离线；macOS 13+ 建议走 ONNX Runtime/CoreML，不要假设 `essentia-tensorflow` arm64 wheel 可直接兼容 macOS 13 |
| **Essentia MAEST** | [官方模型说明](https://github.com/MTG/essentia/blob/master/doc/sphinxdoc/models.rst#maest) | 权重：**CC BY-NC-SA 4.0** | 仓库快照中 `discogs-maest-30s-pw-1.pb` **350.0 MB**；当前官方 `-2` 文件请另行核对 | Discogs 标注数据；`30s-pw-519l` 宣称使用约 400 万首、519 个风格；上下文 5/10/20/30 秒；16 kHz | Apple Silicon 可跑，但 350 MB Transformer 明显重于 EffNet；更适合离线全库索引而非实时计算 |
| **Essentia MusiCNN** | [MSD-MusiCNN 文档](https://github.com/MTG/essentia/blob/master/doc/sphinxdoc/models.rst#msd-musicnn) | 权重：**CC BY-NC-SA 4.0** | 官方仓库中的 Dortmund 风格头约 **3.24 MB**；基础 `msd-musicnn` 权重准确大小未在仓库中核实 | Last.fm Million Song Dataset 最常见的 50 个标签；还提供 MTG-Jamendo mood/theme 等分类头 | 很轻，可 CPU/MPS 或 ONNX；但 50 个 MSD 标签对 `glo / pluggnb` 这种中文/地下细分风格不够细 |
| **Essentia 情绪/能量 heads** | [MTG-Jamendo 56 tags / arousal / engagement](https://github.com/MTG/essentia/blob/master/doc/sphinxdoc/models.rst#moods-and-context) | 权重：**CC BY-NC-SA 4.0** | 分类头通常很小；具体每个 head 大小需从模型元数据核实 | MTG-Jamendo 56 个 mood/theme；DEAM、emoMusic、MuSE 的 valence/arousal（1–9）；engagement/approachability/danceability（基于 Discogs-EffNet embedding） | 与同一个 EffNet embedding 共用 backbone，成本低，是最适合 CrateFlow 的“一次提取、多头评分”组合 |
| **MERT-v1-95M / 330M** | [yizhilll/MERT](https://github.com/yizhilll/MERT)（527 stars）；权重 [95M](https://huggingface.co/m-a-p/MERT-v1-95M)、[330M](https://huggingface.co/m-a-p/MERT-v1-330M) | 代码 Apache-2.0；**权重 CC BY-NC 4.0** | 95M PyTorch 权重 **377.6 MB**；330M **1.26 GB** | 论文称从互联网采集 16 万小时；95M 用其中 1,000 小时子集，330M 用完整数据；95M-public 用 910 小时 Music4All；5 秒上下文、24 kHz；输出音乐 embedding | PyTorch MPS/CPU 可跑；15–30 秒需切 3–6 段聚合。适合离线批量提取 embedding，不适合播放中即时重算 |
| **LAION CLAP** | [LAION-AI/CLAP](https://github.com/LAION-AI/CLAP)（2,389 stars）；[lukewys/laion_clap](https://huggingface.co/lukewys/laion_clap)；[larger_clap_music_and_speech](https://huggingface.co/laion/larger_clap_music_and_speech) | 官方仓库与 `lukewys` 权重：CC0-1.0；`larger_clap_music_and_speech`：Apache-2.0 | `lukewys` 音乐 checkpoint **2.35 GB**；large music-speech Transformers 权重 **776.4 MB** | LAION-Audio-630K，较大音乐模型还加入音乐与 AudioSet；48 kHz、10 秒窗口；音频与文本向量相似度，可零样本分类 | PyTorch MPS/CPU 可跑，但模型较大；10 秒切段，15–30 秒需 2–3 次。适合离线 vibe/微流派标签与检索，不适合高频实时 |
| **Microsoft CLAP 2023** | [microsoft/CLAP](https://github.com/microsoft/CLAP)（679 stars，已归档）；[Zenodo 权重](https://zenodo.org/records/8378278) | 代码 MIT；Zenodo 权重记录为 CC BY 3.0 US，Hugging Face 模型页标为 MS-PL，发布前需人工确认 | 2023 权重 **690 MB**；2022 权重 **2.33 GB** | 4.6M 音频-文本对；2023 配置 44.1 kHz、7 秒；HTSAT + GPT-2 文本编码器；可零样本分类与检索 | PyTorch CPU/MPS 可跑；比 LAION 音乐 checkpoint 小。适合 prompt 化判断“high-energy aggressive glo/trap”，但需校准 |
| **PANNs** | [qiuqiangkong/audioset_tagging_cnn](https://github.com/qiuqiangkong/audioset_tagging_cnn)（1,807 stars）；[Zenodo 权重](https://zenodo.org/records/3987831) | 代码 MIT；权重 CC BY 4.0 | Cnn14 **327 MB**；Cnn6 **23.7 MB**；MobileNetV2 **20.8 MB** | AudioSet 约 5,000 小时、527 个声音事件类别；Cnn14 mAP 0.431、Wavegram-Logmel-CNN 0.439 | PyTorch 可本地运行；但擅长“鼓、贝斯、人声、乐器”等事件，不擅长细分曲风与现场能量 |
| **AST** | [YuanGongND/ast](https://github.com/YuanGongND/ast)（1,487 stars）；[论文](https://arxiv.org/abs/2104.01778) | 代码 BSD-3-Clause；权重是否另附许可证未核实 | README 提供 `.pth`，本次未直接核实文件大小（下载主机阻断） | AudioSet 527 类；16 kHz、约 10.24 秒输入；单模型 0.459 mAP、集成 0.485 | PyTorch CPU/MPS 可跑，但 ViT 类模型重；不适合作为 CrateFlow 首选 |
| **PaSST** | [kkoutini/PaSST](https://github.com/kkoutini/PaSST)（396 stars） | Apache-2.0 | PaSST-S 权重约 **345 MB**；PaSST-L-KD **203 MB** | AudioSet 527 类；32 kHz、10–20 秒窗口；官方单模型 AudioSet mAP 约 0.476 | PyTorch 可本地运行；仍需音乐标签训练头，且 345 MB 权重偏重 |
| **YAMNet** | [TensorFlow Models / YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet)（主仓库 77,614 stars） | Apache-2.0（TensorFlow Models 的 `/research` 目录） | 权重 **15.3 MB**；约 **3.7M** 参数 | AudioSet-YouTube，521 个声音事件；16 kHz、0.96 秒帧；balanced mAP 0.306 | 极轻，但 TensorFlow/Keras 2 依赖且无 MPS 加速；建议转 TFLite/Core ML。粒度不足以做音乐能量或子流派 |

## 各方案细节

### MTG / Essentia

- 2026-12-25 核对 GitHub 页面内嵌的 `stargazerCount`，[MTG/essentia](https://github.com/MTG/essentia) 为 **3,869 stars**；页面简写显示为 3.9k。
- Discogs-EffNet 的定位是 **音乐 embedding + 400 个 Discogs 风格**，训练于 Discogs 元数据标注的曲库。官方说明见 [Discogs-EffNet](https://github.com/MTG/essentia/blob/master/doc/sphinxdoc/models.rst#discogs-effnet)。
- MAEST 是音乐风格 Transformer。官方写明 `30s-pw-519l` 使用扩展后的约 400 万首数据、519 个 Discogs 风格，并认为它在多数下游任务最有效，见 [MAEST](https://github.com/MTG/essentia/blob/master/doc/sphinxdoc/models.rst#maest)。
- 逐项检索官方模型元数据中的 `classes` 数组后确认：
  - [Discogs-EffNet 400 类](https://essentia.upf.edu/models/feature-extractors/discogs-effnet/discogs-effnet-bs64-1.json) 没有 `pluggnb`、`murder` 或 `drill`。Hip Hop 下最接近的是 `Trap`、`Grime`、`Cloud Rap`、`Hardcore Hip-Hop`、`Horrorcore`、`Thug Rap` 等。
  - [MAEST 519 类](https://essentia.upf.edu/models/feature-extractors/maest/discogs-maest-30s-pw-519l-2.json) 同样没有 `pluggnb`、`murder` 或 `drill`，新增 Hip Hop 类包括 `Bass Music`、`Beatbox`、`Hyphy`、`Kwaito` 等，但仍不等于爵士/说唱圈的 `Drill` 标签。
  - 因此 Essentia 不能直接输出这三种小众标签；它的 embedding 可以作为相似歌曲检索、聚类或自建分类头的输入，但需要人工标注、训练/阈值校准和单独验证，不能据此宣称已经准确识别 `pluggnb / murder / drill`。
- 最贴近 DJ 能量的是分类头，而不是单独的风格模型：
  - MTG-Jamendo 56 个 mood/theme：`energetic, party, powerful, heavy, dark, energetic, calm, relaxing, melancholic, soft` 等。
  - DEAM/emoMusic/MuSE：输出 `valence, arousal`（1–9）。Arousal 可作为“唤醒/强度”的基础维度。
  - `engagement_regression`、`danceability`、`mood_aggressive`、`mood_party` 等可补充现场感。
- **许可风险最高但技术最匹配**：MTG 明确写明模型为 CC BY-NC-SA 4.0，商业用途需联系 UPF 获得单独许可；[模型 LICENSE](https://github.com/MTG/essentia-models/blob/master/LICENSE)。Essentia 库本身为 [AGPL-3.0](https://github.com/MTG/essentia)。CrateFlow 若只做免费开源可讨论合规路径，但一旦商业化或闭源分发就不合适。

### MERT

- 官方代码 Apache-2.0，但 Hugging Face 两个权重页面明确标为 **CC BY-NC 4.0**，不能把代码许可证当成权重许可证。
- 95M 模型适合实验：377 MB，5 秒上下文，24 kHz；15–30 秒歌曲需分块并做均值/CLS/分层聚合。
- MERT 输出的是音乐表示，不是 `glo`、`plug` 或“能量 100”标签。需要另训小分类头，例如：
  - 用 MTG-Jamendo 的 mood/theme 作为监督标签；
  - 用 DEAM/emoMusic/MuSE 的 arousal/valence；
  - 用自己人工审核的 DJ 能量相对排序做 pairwise/ranking 训练。
- 不建议在 CrateFlow 中直接实时跑 MERT；应先离线计算 embedding 并缓存。

### LAION CLAP / Microsoft CLAP

- CLAP 的优势是无需先固定标签体系，直接用文本描述：
  - `"a high-energy aggressive glo rap song"`
  - `"a quiet, soft, dreamy R&B song"`
  - `"a dark drill track with heavy 808"`
- LAION README 报告音乐版零样本 GTZAN 约 71%；这说明它可用于粗粒度音乐检索，但不代表对 `pluggnb / glo` 等社区流派有同样准确率。
- 需要做 prompt ensemble 和阈值校准。例如每个类别准备 5–10 条同义描述，取平均相似度；否则模型很容易把“有低频”误判成“高能量”。
- Microsoft CLAP 的 Zenodo 与 Hugging Face 许可证标注不一致，**在进入 Release 前必须先确认**。

### PANNs / AST / PaSST / YAMNet

- 四者都主要训练自 AudioSet，标签是声音事件和乐器事件，不是音乐 mood/subgenre taxonomy。
- 它们可以补充“808、鼓机、人声、失真、噪音、钢琴、合成器”等低层线索，但无法直接判断“我向天发誓比 hide 能量高很多”。
- 其中 YAMNet 最小、PANNs Cnn6/MobileNetV2 较轻；AST/PaSST 更重且对 CrateFlow 的收益不成比例。

## 主流音乐平台的一手核查

- **Spotify**：官方 GitHub 有 [basic-pitch](https://github.com/spotify/basic-pitch)（6,292 stars，Apache-2.0，音频转 MIDI）和 [realbook](https://github.com/spotify/realbook)（132 stars，Apache-2.0，音频 ML 工具）。两者都不是能量/情绪/流派模型。本次未核实到 Spotify 公开其生产环境 mood/vibe 模型。
- **Apple**：官方 [AudioUnitSDK](https://github.com/apple/AudioUnitSDK)（235 stars，Apache-2.0）是音频插件 SDK；未核实到 Apple Music 公开能量/流派分类权重。Sound Analysis 是系统框架，不等于公开的音乐情绪模型。
- **Deezer**：[Spleeter](https://github.com/deezer/spleeter)（28,585 stars，MIT）是成熟的开源分轨工具，可帮助提取鼓/贝斯/人声，但它不做曲风或能量判定。[Audio Based Disambiguation of Music Genre Tags](https://github.com/deezer/audio_based_disambiguation_of_music_genre_tags)（3 stars，无明确许可证）是论文支持数据，不是可下载预训练分类器；[concept_hierarchy](https://github.com/deezer/concept_hierarchy)（4 stars，无明确许可证）是研究代码，也不是现成产品模型。
- **Pandora**：官方 [Music Genome Project 页面](https://www.pandora.com/about/mgp) 说明由受训音乐学者为每首歌分析数百项音乐特征；它没有公开模型或权重。不能据此复制其生产算法。
- **网易云音乐**：本次在 GitHub 组织/仓库层面未找到可核实的第一方音乐能量、情绪或子流派模型。社区 `NeteaseCloudMusicApi`、NCM 解码等项目属于接口/格式工具，不是音频分类模型。

## CrateFlow 现状与推荐方案

3.0.28 起，[energy.py](/Users/a1234/Music/ncm-auto/energy.py) 已接入 **Essentia Discogs-EffNet** 作为主分析后端：一次提取 1280 维音频 embedding，再串行执行 Discogs 400 风格、MTG-Jamendo mood/theme、派对/激进/快乐/放松/悲伤、可舞性与 engagement 头。当前内容能量为 80% Essentia 语义能量 + 20% 原有声学特征；旧 `msd_short_res.pt` 保留为缺少 Essentia 运行时的回退。音频曲风优先于 Serato genre 标签，且不再从 `Hip Hop + R&B` 规则拼出并不存在的 `pluggnb` 输出。

### 首选：Essentia EffNet 多头组合（效果优先，非商业许可）

适合免费开源、非商业版本。成本低、音乐语义最完整。

1. 导入新歌后台任务只解码音频，取 15–30 秒的三个窗口（20%、50%、80%），重采样到 16 kHz。
2. 用 **Discogs-EffNet（18 MB）** 提取一次 embedding。
3. 复用 embedding 同时跑：
   - `genre_discogs400`（400 子流派）
   - `mtg_jamendo_moodtheme`（56 mood/theme）
   - DEAM/emoMusic arousal regression
   - engagement、danceability、aggressive/party 分类头
4. 建议初始能量公式：
   - 40% arousal（归一化到 0–1）
   - 20% engagement
   - 15% danceability
   - 15% drive mood 标签（energetic/party/aggressive/heavy/powerful 减去 calm/relaxing/soft/melancholic）
   - 10% 声学节奏与低频特征（onset、pulse clarity、sub-bass）
5. 用曲库内 5%–95% 分位数映射成 0–100，风格规则最多只允许 ±5 分修正，避免被文件名/BPM 规则带偏。
6. `glo / pluggnb` 等 Discogs 400 没覆盖的细分词，用 CLAP prompt 或人工审核的小型分类头补充，不要靠 BPM 猜。

代价：CC BY-NC-SA 4.0 权重 + AGPL 库，不适合闭源商业发布；且官方当前 arm64 TensorFlow wheel 对旧 macOS 的兼容性需要实测，ONNX Runtime 路线更实际。

### 备选 A：Microsoft CLAP 2023（许可证优先）

- 690 MB、44.1 kHz/7 秒、4.6M 音频文本对；代码 MIT。
- 用自然语言 prompt 生成每个曲目的 vibe 向量，并保留能量校准层。
- 相比 Essentia，它更灵活，能识别 `glo / pluggnb / dark / aggressive / dreamy` 等描述；但能量分数没有“天生正确”的量纲，必须用 100–200 首人工排序曲目校准。
- 注意 Zenodo 与 Hugging Face 许可证不一致，打包前必须确认。

### 备选 B：LAION music CLAP（许可证与生态好）

- 776 MB 的 Apache-2.0 `larger_clap_music_and_speech`，或 CC0 的 2.35 GB `lukewys` 音乐 checkpoint。
- 适合 vibe embedding、相似歌曲检索和“微流派 prompt 补充”。
- 权重更大，本地全库首次分析慢；必须缓存 embedding，不能每次推荐都重新推断。

### 不建议作为首选

- **MERT**：没有现成能量/风格头，且只能非商业使用；适合未来做研究或训练自有模型。
- **PANNs/AST/PaSST/YAMNet**：声音事件标签不是 CrateFlow 需要的音乐能量/子流派语义。
- **任何平台“逆向”标签**：无法验证，也不能保证稳定。

## 建议集成顺序

1. **先做离线评分器，不放在推荐热路径。** 下载完成或曲库扫描时后台计算，按音频内容哈希缓存到 `energy_cache`；BPM 改变时只重新排序缓存，不重新跑模型。
2. **保留现有 46 MB 模型作为即时 fallback。** 新模型未算完时推荐仍可秒出；新分数完成后下次刷新替换。
3. **新增 `profile_version` 和模型版本字段。** 便于以后换模型、重算，以及对比新旧分数。
4. **建立 100–200 首固定验收集。** 尽量覆盖 trap、pluggnb、glo、drill、R&B、house、pop、afro 等，并对相邻歌曲做“接歌更顺/更差”的人工相对判断；指标看排序相关性、Top-5 接歌接受率，而不是只看均方误差。
5. **推荐排序保持 BPM 硬约束。** 在满足 BPM 递增区间/±5 平替后，再用“校准能量距离 + vibe 相似度 + 曲风兼容 + 演出历史”排序。
6. **先小规模验证，再决定许可证路线。** 若 CrateFlow 会商业化，直接从 Microsoft/LAION CLAP 开始；若明确免费非商业开源，再评估 Essentia 组合的 CC BY-NC-SA 合规方式。

## 不要用 Serato 标签评估能量

- Serato 的 genre、comment、crate、color、hot cue 等是用户或历史脚本写入的元数据，不是声学真值；它们可能缺失、过期或反映过去错误的分类结果。
- 用这些标签训练/评分会形成反馈回路，让旧错误永久化，也无法验证模型真的“听懂”歌曲。
- 建议只把音频文件内容（或其哈希）作为模型输入；标题/歌手最多用于去重和展示，不进入能量特征。Serato 标签只能在评分完成后作为输出写回，绝不作为输入。

## 主要来源

- [MTG/essentia](https://github.com/MTG/essentia)
- [Essentia 模型文档与标签清单](https://github.com/MTG/essentia/blob/master/doc/sphinxdoc/models.rst)
- [Essentia 模型仓库与 LICENSE](https://github.com/MTG/essentia-models)
- [MERT 官方代码](https://github.com/yizhilll/MERT)、[论文](https://arxiv.org/abs/2306.00107)、[95M 模型卡](https://huggingface.co/m-a-p/MERT-v1-95M)、[330M 模型卡](https://huggingface.co/m-a-p/MERT-v1-330M)
- [LAION CLAP](https://github.com/LAION-AI/CLAP)、[larger music/speech 模型](https://huggingface.co/laion/larger_clap_music_and_speech)
- [Microsoft CLAP](https://github.com/microsoft/CLAP)、[权重记录](https://zenodo.org/records/8378278)
- [PANNs](https://github.com/qiuqiangkong/audioset_tagging_cnn)、[PANNs 权重](https://zenodo.org/records/3987831)
- [AST](https://github.com/YuanGongND/ast)、[PaSST](https://github.com/kkoutini/PaSST)、[YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet)
- [Spotify basic-pitch](https://github.com/spotify/basic-pitch)、[Deezer Spleeter](https://github.com/deezer/spleeter)、[Pandora Music Genome Project](https://www.pandora.com/about/mgp)
