# 合成示意输出

运行 python -B scripts/self_benchmark.py 时，由程序生成双栏文本与表格公式两份示意文档，目录中不包含正式案例或二进制材料。以下为关键字段节选，实际耗时依环境而异。

```json
{
  "status": "passed",
  "negative_patches_rejected": 2,
  "order_error_before": true,
  "order_error_after": false,
  "span_checks": 2,
  "exponent_checked": true,
  "pre_patch_status": "partial",
  "post_patch_status": "success",
  "strict_validation_errors": []
}
```

该运行例展示的是检查入口。另一个 minimal_example_input.json 演示如何为自己的论文描述输入契约，需传入实际文件，不能拿模板中的假定位置当作真实证据。
