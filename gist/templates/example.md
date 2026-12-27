Doubling the batch size cut training time by **24%** without a drop in accuracy.

:::metrics
Accuracy | 92.6% | +1.2 pp
Train time | 38 min | −12 min
Throughput | 1.8k/s | +31%
:::

```chart
{
  "type": "line",
  "title": "Validation accuracy (%)",
  "labels": ["1k", "2k", "3k", "4k", "5k"],
  "series": [
    {"name": "Batch 64", "values": [29, 61, 68, 88, 92.6]},
    {"name": "Batch 32", "values": [12, 24, 55, 61, 91.4]}
  ]
}
```
