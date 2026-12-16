# Run the whole portal on Windows without Docker (three windows: model service, backend API, Streamlit UI).
# First time:  python -m venv .venv ; .\.venv\Scripts\pip install -r requirements-dev.txt -r frontend\requirements.txt
# Then:        powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1
# The backend imports ..\dse_data.csv into data\dse.db on first start, then keeps it current from www.dse.com.bd.
$root = Split-Path -Parent $PSScriptRoot
$py = if (Test-Path "$root\.venv\Scripts\python.exe") { "$root\.venv\Scripts\python.exe" } else { "python" }
$env:DB_PATH = "$root\data\dse.db"
$env:DSE_CSV_PATH = (Resolve-Path "$root\..\dse_data.csv" -ErrorAction SilentlyContinue).Path
$env:ARTIFACT_DIR = "$root\data\artifacts"
$env:MODEL_URL = "http://127.0.0.1:8001"
$env:API_URL = "http://127.0.0.1:8000"
New-Item -ItemType Directory -Force "$root\data\artifacts" | Out-Null
$common = "`$env:DB_PATH='$env:DB_PATH'; `$env:DSE_CSV_PATH='$env:DSE_CSV_PATH'; `$env:ARTIFACT_DIR='$env:ARTIFACT_DIR'; `$env:MODEL_URL='$env:MODEL_URL'; `$env:API_URL='$env:API_URL';"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "$common cd '$root\backend'; `$env:PYTHONPATH='$root\core;$root\backend'; & '$py' -m uvicorn app.main:app --port 8000"
Start-Sleep -Seconds 5
Start-Process powershell -ArgumentList "-NoExit", "-Command", "$common cd '$root\model_service'; `$env:PYTHONPATH='$root\core;$root\model_service'; & '$py' -m uvicorn model_app.main:app --port 8001"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "$common cd '$root\frontend'; & '$py' -m streamlit run app.py"
Write-Host "UI: http://localhost:8501   API: http://localhost:8000/docs"
Write-Host "First start imports 1.38M rows (about a minute), then fetches DSE days since 2025-02-26 (a few minutes)."
Write-Host "Train the AI model once from the Model page (Retrain) after the data is loaded."
