# 科研图稿导出和文件预检

根目录的 `export_artwork.py` 可单独执行。环境为 Python 3.10 以上、Matplotlib、NumPy、Pillow、PyMuPDF、pypdf 及作图程序本身所需库。仅执行可信的作图脚本。运行过程无需网络、外部命令或交互式窗口。

## 最小示例

```bash
python -X utf8 export_artwork.py examples/journal.json examples/pulse.py output
```

这是自制示例，原图长宽比为 5 比 3，宽度要求 89 毫米，高度上限 78 毫米。输出目录中的 `Pulse.pdf` 应为单页，标题 Pulse A 可提取，线宽下限为 0.5 磅。打开 `preflight.json` 核对每个实测值和 `all_pass`。文件大小随字体和库版本变化。环境要求的 `result.json` 另行核对。

[完整操作说明](SKILL.md) · [期刊字段与预检项目](references/spec_and_preflight_schema.md)

## 维护和测试

修改 `scripts/` 源码后，先在包根目录构建独立脚本，再执行检查。构建器将解析、契约处理、字形转曲、版式、PDF 读写、导出、读回和期刊报告模块按依赖顺序合并。在修改后的版本上重新运行最小示例。

```bash
python -B scripts/build_entry.py
python -B examples/check_export.py
python -B examples/check_stability.py
python -B scripts/self_benchmark.py
python -B scripts/package_audit.py .
```

`check_export.py` 从新建的测试图直接检查 PDF 字体、路径、白底预混、EPS 边界和 TIFF 通道，含矛盾配置与缺失分辨率的反例。`check_stability.py` 检查英寸和厘米单位、无绝对单位比例及多页 TIFF。完整回归的独立入口测试使用隔离模式，依赖需安装在该解释器可直接导入的位置。

通用配置另有 `examples/sample_requirements.json` 和 `examples/sample_plot_script.py`。重复文件名与批量边界测试可分别执行以下命令，务必使用全新的目录。

```bash
python -B examples/check_variants.py . ../s06-check-units
python -B examples/check_duplicate.py . ../s06-check-duplicates
```

EPS 采用文件结构和绘图指令核验，没有外部渲染结果。原图集中使用外置标签、非标准字体、嵌入低像素图或复杂透明遮罩时应额外人工复核。

## Extra file checks

Run `python -B examples/check_blends.py` for a standalone PDF export and `python -B examples/check_eps_pixels.py` for five EPS pixel and resolution checks. The latter reads the image payload and transform in Matplotlib EPS output. Nothing in the tests needs a network connection.

Run `python -B examples/check_native_pdf.py` to check native raster pixels, scalar and per-pixel alpha, vector strokes, text and reported DPI in PDF outputs. The PDF and EPS adapters use scoped image handling on the current renderer. The original draw methods are restored after the save operation.
