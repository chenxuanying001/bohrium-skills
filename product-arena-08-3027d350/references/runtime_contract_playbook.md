# 字段补充与复核

在 `run` 之后读回原题与输出草稿。示例假设题目有 pressure 字段，并且已从本次证据索引核实对应 ID。下面只演示写法。

```json
{
  "status": "partial",
  "patches": [
    {
      "path": "/pressure",
      "value": "2.45 MPa",
      "evidence_ids": ["d1_p1_b005"],
      "reason": "演示数字。实际运行要逐字核对该块中的对象、数值和单位。"
    }
  ]
}
```

嵌套对象可以用 `/answer/pressure`，数组优先作为整个列表写入，附全体来源 ID 并在每行保留细粒度定位。JSON Pointer 中名称内的斜杠用 ~1，波浪线用 ~0。不得更改 case_id。证据表默认只接受当前材料已有的 ID。相同的短 ID 在多个文档出现时无法消歧，统一用含文档前缀的 ID。

缺失项用原契约允许的空值、non_answer_status 和具体 reason 表达。布尔值 false 和数字 0 均可能是真实观察，未知时不可用它们填空。封闭 schema 只放允许键，字段定位另存在 field_provenance.json。自动校验覆盖常见类型和必填字段，复杂 schema 和自然语言限制仍需手工复核。

修订后用 SKILL.md 的 finalize 命令检查。只有真正完成的结果才使用原契约认可的完成状态。若另有人工修订，合并保留之前的记录，验证原图、附件和数值仍可逐一回查。
