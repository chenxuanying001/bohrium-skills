# 案例与批量调用

期刊要求和作图文件已知时直接使用根目录三参数命令。若外部任务单独给出一份输出契约，可用可选的第四项 `--case 文件路径`，并核对生成的 `result.json`。不要将 `preflight.json` 改为结果摘要。

仅当任务明确给出批次文件时，在完整包内运行以下命令，路径按实际情况填写。

```bash
python -B scripts/artwork_toolkit.py run --case input/case.json --work work --output output
```

核对每组输入的路径组合、同名图稿各自的目录、每份报告和最后的汇总。一个批次中的成图失败不能被其余图稿的成功覆盖。若配对不明确，请使用独立入口逐一处理。
