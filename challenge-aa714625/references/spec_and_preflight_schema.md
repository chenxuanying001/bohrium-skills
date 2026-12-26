# 期刊规格与真实文件核验

输入示例见 [journal.json](../examples/journal.json)，配套作图脚本为 [pulse.py](../examples/pulse.py)。

| 输入字段 | 处理和核验 |
|---|---|
| `journal` | 记录期刊名。按 JSON 给出的技术值执行。 |
| `file_name`、`format` | 文件名须匹配指定格式。TIFF、PDF、EPS 均限定单页。 |
| `width_mm`、`max_height_mm` | 宽度按毫米给出，允许 ±0.5 mm。高度为上限。 |
| `dpi` | 通常 300 至 1200。TIFF 读取图像文件目录的 X、Y 分辨率，PDF 通过实际图像的变换矩阵与像素计算。 |
| `color_mode`、`compression` | TIFF 采用 RGB、CMYK 或 Grayscale，压缩要求为 LZW 或 null。 |
| `transparency_allowed` | 禁止透明度时须核验 Alpha、软蒙版与透明度设置。 |
| `fonts` | 矢量格式支持 embed、outline，TIFF 填 null。 |
| `min_line_width_pt` | 矢量格式所有描边的下限，以磅计。TIFF 填 null。 |
| `max_file_size_mb` | 文件字节数上限按 1 MB = 1,048,576 字节换算。 |

期刊报告顶层有 `file`、`checks` 和 `all_pass`。每项均有 `required`、`measured` 和布尔值 `pass`，实测值保留原始量纲的数值类型。

- 通用项目为 `format`、`width_mm`、`height_mm`、`file_size_mb`。
- TIFF 还包括 `dpi`、`color_mode`，要求 LZW 时还包括 `compression`。
- PDF 与 EPS 检查 `fonts`、`min_line_width_pt`，有内嵌图像时检查实际 `dpi`。
- 禁止透明度时核验 `transparency`。未通过的原始位图分辨率、缺字或画面完整性检查需一并报告。

通用规格另支持指定固定高度、分轴单位和分辨率对象。这些规格使用扩展报告格式。
