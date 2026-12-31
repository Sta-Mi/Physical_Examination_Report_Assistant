# 体检报告业务工具

四个函数位于 `business_tools`，对应设计说明书 6.3.2–6.3.5。可从 Python 导入，也可通过 `dispatch(request)` 和标准输入 JSON 调用。请求使用 `task_type`、`params`、`session_id`，返回 `success`、`data`、`message`。会话由上层维护。

| 函数 | 入参 | 主要结果 |
|---|---|---|
| `report_extract` | `file_path` | `items`、`groups`、`report_date`、`user_info`、`unresolved`、`warnings` |
| `indicator_interpret` | `indicator`、`user_info` | 参考区间判读、程度、原报告标记、解释及引用 |
| `abnormal_aggregate` | `abnormal_list` | 异常清单、分级统计、身体系统、科室及待核对项 |
| `history_compare` | `reports` | 日期序列、同项趋势、相邻变化率、连续异常提示 |

## 调用示例

从服务器的项目根目录运行。

```bash
PY=/home/shnh/DATA/zjy/conda_envs/vllm_env/bin/python
printf '%s\n' '{"task_type":"indicator_interpret","params":{"indicator":{"name":"血红蛋白","value":"110","unit":"g/L","reference":"130–175"},"user_info":{"age":45,"sex":"male"}},"session_id":"demo"}' |
  "$PY" -B -m business_tools
```

抽取输出的 `items` 可逐条送入判读。确认后补充 `report_date`、周岁、性别及检验方法信息。只有受控实验室配置应提供 `verified_standards`，用于原报告无区间时按既有 WS/T 规则查找。判读结果列表可直接交给聚合。历史报告以 `report_date`（YYYY-MM-DD）和 `items` 为核心字段，可附 `user_info`、`subject_id`。调用方应确认各报告来自同一人；如提交身份标记则所有报告都须使用同一值。

## 规则与限制

- 抽取支持最大 10 MB 的 PDF 和常见图片，PDF 最多 20 页。PDF 表格先经 Poppler 提取，扫描页和图片用 RapidOCR 本地识别。行级规则提取常见定量行和尿蛋白、尿糖、尿潜血的定性行。复杂表头、拼接、无明确对应关系的字段请手动补录。
- 未匹配行最多尝试 3 次 DeepSeek API 字段补全。仅在显式开启后发送通过检测项目与字段校验的单行。仅接受可以在原行中找到的候选字段，候选和 OCR 置信度低于 0.8 的行需确认。候选字段未经确认时不参与判读。超过 30% 的候选行需要核对或未解析时给出补录提示。这个比例基于识别到的候选行。输出不包含原始报告文本、姓名、电话、证件号或地址字段。此项目的测试使用虚构资料。
- 默认使用本地规则。可在允许向 DeepSeek 发送受限检验行的场景设置 `REPORT_EXTRACT_LLM=1`，并配置 `DEEPSEEK_API_KEY`。完整文件不会提交到 API。Poppler 需要 `pdfinfo`、`pdftotext` 和 `pdftoppm`。当前 Conda 环境已有 ONNX Runtime、OpenCV、Pillow 等依赖，附加 OCR 包局部安装在 `.ocr-deps/`。
- 判读优先使用报告区间，复用 `medical_sources/cn_reference/interpret.py`。中文解释按指标匹配已有知识卡，保留发布机构、章节和链接。用相对偏离幅度作界面分组，≥20% 为中度、其余为轻度。该阈值为项目展示口径。危急值仅采信已确认的报告标记。图片识别的危急值标记需要人工确认，不能根据偏离幅度推导危急值。
- 历史比较按周期间隔核对同项数值，支持血红蛋白和红细胞比容的明确单位等值换算。不同单位或已知不同标本、方法不直接计算。未知采样条件的血糖不参与数值趋势。缺期打断连续异常和相邻计算。连续至少两期异常时提示跟踪。定性结果可用于单次解读，暂不计算数值趋势。

## 验证

```bash
"$PY" -m pip install --target business_tools/.ocr-deps --no-deps -r business_tools/requirements-ocr.txt
REPORT_OCR_TEST=1 REPORT_EXTRACT_LLM=0 "$PY" -B -m unittest -v business_tools.test_tools
```

测试覆盖文本 PDF、扫描 PDF、图片、模拟 DeepSeek 字段补全、WS/T 回退、单位和标记冲突、定性尿检、危急值置顶、历史别名匹配及恢复趋势。业务工具可独立调用，Web 接入、Agent 路由与系统级并发和时延验收属于上层工作。
