# 启动脚本：首次运行自动准备环境、装依赖、构建索引
# 用法： .\run.ps1 [端口]     默认 8010
# 要求：Python 3.10+（优先用 py 启动器，其次 python / python3）
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Find-Python {
    $cands = @(
        @{ exe = 'py';      args = @('-3') },
        @{ exe = 'python';  args = @() },
        @{ exe = 'python3'; args = @() }
    )
    foreach ($c in $cands) {
        $cmd = Get-Command $c.exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        try {
            $out = & $cmd.Source @($c.args) -c "import sys;print(sys.version_info[0])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                return @{ exe = $cmd.Source; args = $c.args }
            }
        } catch { }
    }
    return $null
}

$venvPy = Join-Path $root '.venv\Scripts\python.exe'

if (-not (Test-Path $venvPy)) {
    Write-Host '[1/4] 准备 Python 环境...' -ForegroundColor Cyan

    $py = $null
    $bundled = Join-Path $root 'runtime\python\python.exe'
    if (Test-Path $bundled) {
        $py = @{ exe = $bundled; args = @() }
    } else {
        $py = Find-Python
    }

    if (-not $py) {
        Write-Host ''
        Write-Host '未找到可用的 Python。' -ForegroundColor Red
        Write-Host '请先安装 Python 3.10+（安装时勾选 Add to PATH），或用 Docker：' -ForegroundColor Yellow
        Write-Host '  docker build -t learning-support-mvp .' -ForegroundColor Yellow
        Write-Host '  docker run -p 8010:8010 learning-support-mvp' -ForegroundColor Yellow
        throw '缺少 Python 运行时'
    }

    Write-Host ("      使用解释器：" + $py.exe) -ForegroundColor DarkGray
    & $py.exe @($py.args) -m venv .venv
    if (-not (Test-Path $venvPy)) { throw '创建虚拟环境失败' }

    Write-Host '[2/4] 安装依赖...' -ForegroundColor Cyan
    & $venvPy -m pip install --disable-pip-version-check -q -r requirements.txt
}

if (-not (Test-Path 'data\runtime\index.json')) {
    Write-Host '[3/4] 构建知识库索引与图谱...' -ForegroundColor Cyan
    & $venvPy 'scripts\build_index.py'
}

$port = if ($args.Count -ge 1) { $args[0] } else { '8010' }

Write-Host '[4/4] 启动服务' -ForegroundColor Cyan
Write-Host ''
Write-Host "  地址： http://127.0.0.1:$port" -ForegroundColor Green
Write-Host '  账号： teacher/teacher123  reviewer/review123  coordinator/coord123  admin/admin123  student/student123' -ForegroundColor DarkGray
Write-Host ''
Start-Process "http://127.0.0.1:$port"

& $venvPy -m uvicorn app.main:app --host 127.0.0.1 --port $port