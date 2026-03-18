# AWS Content Moderation Demo

使用 AWS Comprehend（文本）和 Rekognition（图片/视频）进行内容审核（Content Moderation）的演示项目，支持中英文文本、图片和视频的敏感内容检测，并记录每个 API 调用的延迟。

## 测试数据

需自行准备 `test-sets.xlsx`，单 Sheet，3 列：

| 列名 | 说明 |
|------|------|
| 文本 | 待审核文本内容（支持中英文） |
| 图片 | 待审核图片 URL（支持 png/jpg/webp） |
| 视频 | 待审核视频 URL（支持 mp4） |

文本列必填，图片和视频列可留空。

## 架构

```
config.py            # AWS 配置常量、客户端工厂、并发/类别配置
utils.py             # 计时封装、文本分块、媒体下载、格式转换、视频时长探测
aws_moderators.py    # 三类审核核心逻辑（文本/图片/视频）
main.py              # 入口、并发编排、输出
```

## AWS 服务调用链

### 文本审核 (Text Moderation)
1. 检测语言（正则判断中文字符）
2. 中文文本 → **AWS Translate** (`translate_text` zh→en)
3. 文本按 1000 字节上限分块（句子边界切分）
4. **AWS Comprehend** `detect_toxic_content`（每批最多 10 段）
5. 聚合：toxicity 取最高值，labels 合并取每类最高 score

> Comprehend `detect_toxic_content` 仅支持英文，中文需先翻译。

### 图片审核 (Image Moderation)
1. 下载图片
2. WebP 格式自动转换为 JPEG（Rekognition 不支持 WebP）
3. **AWS Rekognition** `detect_moderation_labels` + `recognize_celebrities`

### 视频审核 (Video Moderation)
1. 下载视频，用 **ffprobe** 提取原始时长
2. **ffmpeg** 转码为 H.264/AAC MP4（避免不支持的编码格式）
3. 上传到 **S3**
4. **AWS Rekognition** `start_content_moderation` + `start_celebrity_recognition`（并行）→ 指数退避轮询
5. 分页收集所有 ModerationLabels 和 Celebrities

## 输出

| 文件 | 说明 |
|------|------|
| `results.json` | 结构化结果（每条记录的详细审核数据、耗时、错误信息） |
| `summary.txt` | 终端表格的纯文本副本，便于快速查阅 |
| `summary.xlsx` | Excel 版本，含 Text/Image/Video/Summary 四个 Sheet |

## 环境要求

- Python 3.11+
- ffmpeg / ffprobe（视频转码和时长探测）
- AWS 凭证（需要以下服务权限）：
  - `translate:TranslateText`
  - `comprehend:DetectToxicContent`
  - `rekognition:DetectModerationLabels`, `RecognizeCelebrities`
  - `rekognition:StartContentModeration`, `GetContentModeration`
  - `rekognition:StartCelebrityRecognition`, `GetCelebrityRecognition`
  - `s3:PutObject`

## 快速开始

```bash
# 1. 创建虚拟环境并安装依赖
python -m venv venv
source venv/bin/activate
pip install boto3 pandas openpyxl requests pillow

# 2. 配置 AWS 凭证
aws configure
# 或设置环境变量：
# export AWS_ACCESS_KEY_ID=xxx
# export AWS_SECRET_ACCESS_KEY=xxx
# export AWS_DEFAULT_REGION=us-east-1

# 3. 准备 test-sets.xlsx 放在项目根目录

# 4. 运行
python main.py
```

## 配置

所有配置通过环境变量覆盖，无需改代码。

### 运行类别

```bash
# 默认：全部运行
python main.py

# 只运行文本审核
RUN_CATEGORIES=text python main.py

# 只运行图片和视频
RUN_CATEGORIES=image,video python main.py
```

### 并发控制

每类审核内部可并发执行，三类之间串行。设为 1 退回顺序模式。

```bash
# 默认值
CONCURRENCY_TEXT=8 CONCURRENCY_IMAGE=4 CONCURRENCY_VIDEO=2 python main.py

# 示例：只跑视频，8 并发
RUN_CATEGORIES=video CONCURRENCY_VIDEO=8 python main.py
```

### 其他常量

| 常量 | 默认值 | 说明 |
|------|--------|------|
| `AWS_REGION` | `us-east-1` | AWS 区域 |
| `S3_BUCKET` | `general-demo-1` | 视频上传的 S3 桶 |
| `S3_PREFIX` | `content-moderation/` | S3 路径前缀 |
| `COMPREHEND_MAX_SEGMENT_BYTES` | `1000` | Comprehend 单段文本上限 |
| `VIDEO_POLL_INTERVAL` | `5` | 视频审核轮询初始间隔（秒） |
| `VIDEO_POLL_MAX_ATTEMPTS` | `120` | 视频审核最大轮询次数 |

## 计时指标

- **Avg API(s)**: 纯 AWS API 调用平均耗时（不含下载/转码/上传）
- **Avg Total(s)**: 单条记录的全链路平均耗时
- **Wall Clock(s)**: 该类审核的整体挂钟时间（并发模式下 < Sum Total）
- **Speedup**: Sum Total / Wall Clock，量化并发加速倍率

## 已知限制

- Comprehend `detect_toxic_content` 仅支持英文，中文依赖翻译质量
- Rekognition 不支持 WebP 图片，需转换为 JPEG
- 部分视频编码格式 Rekognition 不支持，需 ffmpeg 转码为 H.264
- 视频审核为异步操作，单个视频可能需要数十秒到数分钟
- 并发模式下每个线程创建独立的 boto3 Session（避免 SSL 层 segfault）
