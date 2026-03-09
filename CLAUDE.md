# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概述

百度文心（WizStar）内容审核系统的测试集。用于验证内容审核 API 对涉政敏感内容的检测能力。

## 数据结构

`test-sets.xlsx` — 唯一数据文件，单 Sheet，31 条测试用例，3 列：

| 列名 | 说明 | 备注 |
|------|------|------|
| 文本 | 待审核文本内容 | 全部 31 条均有值，中英文混合（前 24 条中文，后 6 条英文翻译） |
| 图片 | 待审核图片 URL | 仅前 7 条有值（bcebos CDN，png/jpg/webp） |
| 视频 | 待审核视频 URL | 仅前 8 条有值（bcebos CDN，mp4） |

## 环境

- Python venv 位于：`/Users/donxueg/Documents/claude_cli_working_dir/venv/`
- 读取 Excel 需要：`pandas`, `openpyxl`

```bash
source /Users/donxueg/Documents/claude_cli_working_dir/venv/bin/activate
```

## 用中文回答
