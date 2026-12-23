FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1

RUN python -m pip install --no-cache-dir 'jsonschema>=4.26,<5' 'tzdata>=2025.2'

COPY render_skill.py snapshots.py ./
COPY contracts/indicator.schema.json contracts/
COPY usd_liquidity/ usd_liquidity/
COPY ai_capex_credit/ ai_capex_credit/
COPY dealer_plumbing/ dealer_plumbing/
COPY bank_cre_stress/ bank_cre_stress/
COPY private_credit/ private_credit/
COPY regime_rules/ust_duration_compass/ regime_rules/ust_duration_compass/
COPY docs/naive-vs-asof-diff.md docs/
COPY evals/voyager-offline/ evals/voyager-offline/

CMD ["python", "evals/voyager-offline/verify_offline.py"]
