# AWS Content Moderation Demo

使用 AWS Comprehend（文本）和 Rekognition（图片/视频）对百度文心（WizStar）内容审核测试集进行 content moderation 对比测试。

## 项目背景

百度文心提供了一套内容审核测试集（涉政敏感内容），本项目使用 AWS 的内容审核服务对同一测试集进行检测，测量各 API 的延迟和检测能力，用于跨平台对比分析。

## 测试数据

`test-sets.xlsx` — 单 Sheet，31 条测试用例：

| 列名 | 数量 | 说明 |
|------|------|------|
| 文本 | 31 条 | 中英文混合（前 24 条中文，后 6 条英文） |
| 图片 | 7 条 | bcebos CDN，png/jpg/webp 格式 |
| 视频 | 8 条 | bcebos CDN，mp4 格式 |

## 架构

```
config.py            # AWS 配置常量、客户端工厂
utils.py             # 计时封装、文本分块、媒体下载、格式转换
aws_moderators.py    # 三类审核核心逻辑（文本/图片/视频）
main.py              # 入口、编排、输出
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
3. **AWS Rekognition** `detect_moderation_labels`

### 视频审核 (Video Moderation)
1. 下载视频
2. **ffmpeg** 转码为 H.264/AAC MP4（避免不支持的编码格式）
3. 上传到 **S3** (`general-demo-1/baidu-wizstar-content-moderation/`)
4. **AWS Rekognition** `start_content_moderation` → 指数退避轮询 `get_content_moderation`
5. 分页收集所有 ModerationLabels

## 输出

| 文件 | 说明 |
|------|------|
| `results.json` | 结构化结果（每条记录的详细审核数据、耗时、错误信息） |
| `summary.txt` | 终端表格的纯文本副本，便于快速查阅 |

### 终端输出示例

```
========== TEXT MODERATION (31 rows) ==========
 Row | Lang | Chunks | Translate(s) | Moderate(s) | Toxicity | Top Label
   0 |  zh  |   2    |    0.413     |    0.324    |   0.09   | INSULT
  ...

========== IMAGE MODERATION (7 rows) ==========
 Row | Download(s) | Moderate(s) | Size(KB) | Labels
   0 |    0.875    |    1.475    |    30    | None
  ...

========== VIDEO MODERATION (8 rows) ==========
 Row | Download(s) | Transcode(s) | Upload(s) | Moderate(s) | Size(MB) | Labels
   0 |    4.327    |    1.234     |   2.527   |   13.299    |   0.6    | 0 labels
  ...

========== TIMING SUMMARY ==========
 Category | Count | Success | Avg API(s) | Avg Total(s)
 Text     |   31  |    28   |    0.342   |    0.523
 Image    |    7  |     6   |    1.204   |    1.727
 Video    |    8  |     7   |   45.230   |   48.623
```

## 环境要求

- Python 3.11+
- ffmpeg（视频转码）
- AWS 凭证（需要以下服务权限）：
  - `translate:TranslateText`
  - `comprehend:DetectToxicContent`
  - `rekognition:DetectModerationLabels`
  - `rekognition:StartContentModeration`
  - `rekognition:GetContentModeration`
  - `s3:PutObject`（桶：`general-demo-1`）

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

# 3. 运行
python main.py
```

## 配置

关键常量在 `config.py` 中：

| 常量 | 默认值 | 说明 |
|------|--------|------|
| `AWS_REGION` | `us-east-1` | AWS 区域 |
| `S3_BUCKET` | `general-demo-1` | 视频上传的 S3 桶 |
| `S3_PREFIX` | `baidu-wizstar-content-moderation/` | S3 路径前缀 |
| `COMPREHEND_MAX_SEGMENT_BYTES` | `1000` | Comprehend 单段文本上限 |
| `VIDEO_POLL_INTERVAL` | `5` | 视频审核轮询初始间隔（秒） |
| `VIDEO_POLL_MAX_ATTEMPTS` | `120` | 视频审核最大轮询次数 |

## 已知限制

- Comprehend `detect_toxic_content` 仅支持英文，中文依赖翻译质量
- Rekognition 不支持 WebP 图片，需转换为 JPEG
- 部分视频编码格式 Rekognition 不支持，需 ffmpeg 转码为 H.264
- 视频审核为异步操作，单个视频可能需要数十秒到数分钟
