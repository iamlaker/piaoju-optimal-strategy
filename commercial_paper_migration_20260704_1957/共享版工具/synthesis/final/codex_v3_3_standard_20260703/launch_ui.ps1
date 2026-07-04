$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$env:PYTHONPATH = Join-Path $root "src"
$env:BILL_DB_PATH = Join-Path $root "data\strategy_1231_standard_answer.sqlite"
python -m streamlit run "src\bill_agent\app.py" --server.port 8505 --server.headless true
