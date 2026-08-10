# 飞书公式写作指南

飞书文档中的数学不要依赖 Markdown 或普通文本的 LaTeX 自动识别。统一使用完整的公式标签：

```html
<equation>\mathcal{K}_{\mathrm{int}}(\theta)=\left\{k\in\mathcal{K}:\Delta Q_\theta(k)&lt;\epsilon\right\}</equation>
```

其中 `&lt;` 是为了安全地出现在 XML 风格标签中；也可以根据飞书 CLI 的转义要求处理其他 XML 保留字符。

不要写成：

```text
$\mathcal{K}_{\mathrm{int}}(\theta)=...$
$$...$$
\( ... \)
\[ ... \]
```

也不要把 `\mathrm{int}`、`\mathbb{E}`、`\frac{a}{b}` 等命令裸放在普通段落中。完整表达式必须位于同一个 `<equation>...</equation>` 内，标签外只写解释。

推荐顺序：

1. 先用自然语言说明公式要定义什么；
2. 单独插入公式；
3. 逐一解释符号、条件和直觉；
4. 说明公式能支持什么、不能支持什么。

创建或更新飞书文档后必须回读检查：公式是否被渲染、是否出现“无效公式”、上下标和分式是否完整。`paperflow.py stage2-audit` 会检查未闭合的公式标签、裸 LaTeX 命令和错误分隔符。
