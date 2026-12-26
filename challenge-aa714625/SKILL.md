---
name: sci-artwork-export-preflight
description: "Export an existing Matplotlib make_figure() to a journal-sized TIFF, PDF or EPS. Reopen the file and check width, height limit, image resolution, color, transparency, fonts, stroke widths and size. 科研图稿导出、字体嵌入或转曲、文件预检。"
---

# 规范导出科研图稿

从用户提供的技术要求 JSON 和可信的作图脚本开始。确认 `make_figure()` 返回 Matplotlib Figure。已有的数据值、曲线、标尺、图例、误差棒和单位均须保留。

## 直接执行

使用与本说明同目录的独立脚本。将以下三个路径依次替换为本次要求、作图脚本与新的输出目录。也可以把根目录 `export_artwork.py` 单独复制到工作区执行，不需要其他包内文件。

```bash
python -X utf8 export_artwork.py "输入/要求.json" "输入/fig_example.py" "输出"
```

常规三参数调用无需 `case.json`。只用本地预装的 Python 库，不下载字体或软件。单例时间预算 120 秒。不要在计时任务中运行样例或测试集。每组输入单独执行，避免同名文件覆盖。

## 对照原始要求

- `file_name` 须与最终文件名一致。只导出一页。宽度误差限 0.5 毫米，按原比例计算高度，超出 `max_height_mm` 时在上限内重排图文。不要用紧裁剪改变画布。
- TIFF 按目标 DPI 直接渲染。核对实际像素、两个分辨率标签、颜色模式、透明通道与压缩标签。LZW 的 TIFF 编码为 5。
- PDF 和 EPS 保留向量路径。要求 `embed` 时检查非 Type 3 的嵌入字体及文字。要求 `outline` 时检查文字已转为路径，不能遗留字体或可提取文字。检查最细描边，包括刻度、网格、误差棒、图例和坐标轴。禁用透明度时按白底合成，各颜色分量采用 α × 原值 + (1 − α)。
- 含位图时同时检查原始像素与实际印刷尺寸。容器分辨率不能证明原始细节足够。低分辨率输入如实标出，切勿仅改标签或放大插值后宣称已恢复细节。

## 读取交付物

实际打开成图，检查显示范围、负号、希腊字母、上下标、旋转刻度和外置图例。核对 `preflight.json` 中 `file`、`checks` 和 `all_pass`。每个检查含 `required`、实测 `measured` 与布尔 `pass`。所有适用项目通过时 `all_pass` 才为真。精确字段见 [规格与报告](references/spec_and_preflight_schema.md)。

若检查失败，先定位原图与要求的冲突。在工作副本修正可验证的排版或导出问题，重新导出、读回。不要手改报告。缺字、缺原始位图或超出文件上限无法解决时，说明影响及缺少的材料。EPS 只进行文件结构、绘图指令和几何检查，不声称用外部应用渲染过。

如环境另外规定 `result.json`，核对实际案例编号、字段类型、产物引用和未完成项。参考 [批量与案例调用](references/harbor_execution_playbook.md)。
