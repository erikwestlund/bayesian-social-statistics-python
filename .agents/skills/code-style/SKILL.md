---
name: code-style
description: Use before writing or editing any Python code in this project (functions, scripts, notebook cells) and before showing Python code in a post. Lines fit in 80 characters; a call that does not fit puts each argument on its own line with a trailing comma. Ruff formats and lints it; run uv run python tools/format.py.
---

# Code style

Code should make it easy to see what is going on. Erik's rule, in every
project in the series (R, Python, Stata) and in code shown in posts:

- Lines fit in 80 characters.
- A call that fits on one line stays on one line.
- A call that does not fit puts each argument on its own line, indented one
  level, with a trailing comma and the closing parenthesis on its own line.
  Never put two arguments on one continuation line.
- Nested calls follow the same rule at each level.

```python
intercept_priors = [
    priors.normal(0, 0.2),
    priors.normal(0, 0.5),
    priors.normal(0, 1),
]

priors.plot_priors(
    intercept_priors,
    xlabel="α, expected adult SES at family SES = 0 (SD)",
    limits=(-3, 3),
)
```

## Formatter and linter

[Ruff](https://docs.astral.sh/ruff/) applies the rule, in `.py` files and
`.ipynb` notebooks. `pyproject.toml` sets an 80-character line and adds the
trailing-comma rule (COM812) to Ruff's default lint rules.

- `uv run python tools/format.py` formats and fixes everything. It runs the
  formatter, adds trailing commas, then formats again: the trailing commas
  are what put one argument per line.
- `uv run python tools/format.py --check` reports only and exits 1 if
  anything needs fixing. Run it before committing.
- Ruff warns that COM812 can conflict with the formatter. That is expected:
  the second formatter pass settles it.
- Long strings are not split. A single argument that is still too long stays
  on its own line.

A trailing comma keeps a call expanded. To collapse a call that now fits,
remove the trailing comma and run the formatter.

## Code in posts

Code shown in a post matches the notebook exactly, formatted the same way.
See the R and Stata projects' `code-style` skills for their tabs.
