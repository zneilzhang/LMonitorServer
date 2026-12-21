#Requires -Version 3.0
<#
.SYNOPSIS
    LMonitorServer Windows 探针安装脚本：安装探针文件 + 写配置 + 注册计划任务 LMonitorServerProbe（开机自启，常驻）。

.DESCRIPTION
    运行环境：Windows 7 / 10 / 11 与 Windows Server 2016+ 自带的 Windows PowerShell 5.1，必须以管理员身份运行。
    动作（幂等，可重复执行）：
      1. 校验管理员权限与参数
      2. 建立 C:\ProgramData\LMonitorServer\，把探针复制过去
         - 优先用本脚本同目录的 lmonitorserver-probe.ps1（离线安装）
         - 否则从 ${Server}/install/probe-windows.ps1 下载（自签证书必须跳过校验）
      3. 写 C:\ProgramData\LMonitorServer\probe.conf（SERVER / KEY / INTERVAL），并用 icacls 限制为 SYSTEM+Administrators 可读
      4. 停掉并删除旧的计划任务 LMonitorServerProbe（忽略错误），再用 schtasks 重建：
         cmd 包装 + ">> probe.log 2>&1" 把探针的 stdout/stderr 收进日志（探针是无限循环，不能用 /RI）
         若 schtasks 失败（例如 /TR 超过 262 字符上限），回退 Register-ScheduledTask
      5. schtasks /Run 立即启动

.PARAMETER Server
    LMonitorServer 服务端地址，如 https://192.0.2.10

.PARAMETER Key
    探针密钥（服务器新增/轮换时仅展示一次）

.PARAMETER Interval
    采集间隔秒，默认 5

.EXAMPLE
    # 管理员 PowerShell 中执行（脚本同目录带 lmonitorserver-probe.ps1 可离线安装）
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Server https://192.0.2.10 -Key <KEY>

.EXAMPLE
    # 从服务端下载并执行（旧版 PowerShell 需显式启用 TLS1.2，并用 .NET 证书策略忽略自签证书；
    # 不可用 PowerShell 脚本块回调 {$true}，在 TLS 线程执行会报无 Runspace 错误）
    $ErrorActionPreference = 'Stop';
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {};
    [Net.ServicePointManager]::ServerCertificateValidationCallback = $null;
    if (-not ('LMonitorServerTrustAllCerts' -as [type])) { Add-Type -TypeDefinition 'using System.Net; using System.Security.Cryptography.X509Certificates; public class LMonitorServerTrustAllCerts : ICertificatePolicy { public bool CheckValidationResult(ServicePoint s, X509Certificate c, WebRequest r, int p) { return true; } }' };
    [Net.ServicePointManager]::CertificatePolicy = New-Object LMonitorServerTrustAllCerts;
    iwr -UseBasicParsing https://192.0.2.10/install/windows.ps1 -OutFile $env:TEMP\windows.ps1;
    & $env:TEMP\windows.ps1 -Server https://192.0.2.10 -Key <KEY>

.NOTES
    本文件以 UTF-8 with BOM 保存（Windows PowerShell 5.1 需要 BOM 才能正确解析中文）。
#>
[CmdletBinding()]
param(
    [string]$Server = '',
    [string]$Key = '',
    [string]$KeyFile = '',
    [int]$Interval = 5
)

# 故意用 Continue：PowerShell 5.1 里 "2>&1" 接原生 exe 会把 stderr 变成 ErrorRecord，
# 在 Stop 模式下会误判成终止错误（schtasks 找不到任务的提示就会直接中断脚本）。
$ErrorActionPreference = 'Continue'

# ---------------------------------------------------------------- 常量
$InstallDir = 'C:\ProgramData\LMonitorServer'
$ProbeName = 'lmonitorserver-probe.ps1'
$ProbePath = Join-Path $InstallDir $ProbeName
$ConfPath = Join-Path $InstallDir 'probe.conf'
$LogPath = Join-Path $InstallDir 'probe.log'
$TaskName = 'LMonitorServerProbe'
$ProbeUrlPath = '/install/probe-windows.ps1'
# schtasks /TR 的命令行长度上限是 262 字符（含引号），超长直接走 Register-ScheduledTask 回退
$SchTasksMaxCmdLength = 262

# ---------------------------------------------------------------- 输出
function Write-Info {
    param([string]$Message)
    Write-Host ('[lmonitorserver-install] ' + $Message)
}

function Write-Warn {
    param([string]$Message)
    Write-Host ('[lmonitorserver-install] 警告: ' + $Message) -ForegroundColor Yellow
}

function Fail {
    param([string]$Message)
    try { [Console]::Error.WriteLine('[lmonitorserver-install] 错误: ' + $Message) } catch { Write-Host ('[lmonitorserver-install] 错误: ' + $Message) }
    exit 1
}

function Show-Usage {
    Write-Host ''
    Write-Host '用法: powershell.exe -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Server <URL> -Key <PROBE_KEY> [-Interval 5]'
    Write-Host '      powershell.exe -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Server <URL> -KeyFile <KEY_FILE> [-Interval 5]'
    Write-Host ''
    Write-Host '参数:'
    Write-Host '  -Server    LMonitorServer 服务端地址，如 https://192.0.2.10（必填）'
    Write-Host '  -Key       探针密钥，服务器新增/轮换时仅展示一次（必填，二选一）'
    Write-Host '  -KeyFile   含探针密钥的文件（供远程下发，密钥不出现在命令行）'
    Write-Host '  -Interval  采集间隔秒，默认 5'
    Write-Host ''
}

# ---------------------------------------------------------------- 1) 管理员权限
# 计划任务要写 ProgramData、注册 SYSTEM 任务，必须提升权限
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Fail '请以管理员身份运行 PowerShell（开始菜单搜索 PowerShell → 右键"以管理员身份运行"，或用提升后的会话执行本脚本）'
}

# ---------------------------------------------------------------- 2) 参数校验
if (-not $Key -and $KeyFile) {
    # v2.0：远程下发时密钥写在受限 ACL 的临时文件里，避免出现在命令行
    if (-not (Test-Path -LiteralPath $KeyFile)) {
        Fail ('-KeyFile 指定文件不存在：' + $KeyFile)
    }
    try {
        $Key = (Get-Content -LiteralPath $KeyFile -Raw).Trim()
    } catch {
        Fail ('读取 -KeyFile 失败：' + $_.Exception.Message)
    }
}
if (-not $Server -or -not $Key) {
    Show-Usage
    Fail '缺少 -Server 或 -Key/-KeyFile 参数'
}
$Server = $Server.Trim().TrimEnd('/')
if ($Server -notmatch '^https?://') {
    Fail '-Server 必须以 http:// 或 https:// 开头'
}
# -Server 与 -Key 会被拼进计划任务的 cmd 命令行，必须挡掉 cmd 元字符（& | < > ^ " ' 空格等）
if ($Server -match '[&|<>^"''\s]') {
    Fail '-Server 含 cmd 元字符（& | < > ^ 引号 空格），无法安全写入计划任务命令行'
}
if ($Key -notmatch '^[A-Za-z0-9._:-]+$') {
    Fail '-Key 含非法字符（仅允许字母数字与 . _ : -）'
}
if ($Interval -lt 1 -or $Interval -gt 3600) {
    Fail '-Interval 必须是 1..3600 之间的整数秒'
}
$MaskedKey = '****'
if ($Key.Length -gt 4) { $MaskedKey = $Key.Substring(0, 4) + '****' }

Write-Info ('服务端: ' + $Server)
Write-Info ('密钥: ' + $MaskedKey + '（安装输出不回显明文）')
Write-Info ('采集间隔: ' + $Interval + ' 秒')

# ---------------------------------------------------------------- 3) 目标目录与探针文件
if (-not (Test-Path -LiteralPath $InstallDir)) {
    try {
        New-Item -ItemType Directory -Path $InstallDir -Force -ErrorAction Stop | Out-Null
    } catch {
        Fail ('创建目录失败：' + $InstallDir + '：' + $_.Exception.Message)
    }
}
Write-Info ('安装目录: ' + $InstallDir)

$sourcePath = ''
if ($PSScriptRoot) {
    $candidate = Join-Path $PSScriptRoot $ProbeName
    if (Test-Path -LiteralPath $candidate) { $sourcePath = $candidate }
}
if ($sourcePath) {
    Write-Info ('使用本地探针文件: ' + $sourcePath)
    if ($sourcePath -ne $ProbePath) {
        try {
            Copy-Item -LiteralPath $sourcePath -Destination $ProbePath -Force -ErrorAction Stop
        } catch {
            Fail ('复制探针失败：' + $_.Exception.Message)
        }
    }
} else {
    $downloadUrl = $Server + $ProbeUrlPath
    Write-Info ('未找到同目录探针文件，开始下载: ' + $downloadUrl)
    try {
        # 服务端为自签 HTTPS 证书：跳过校验 + 显式启用 TLS1.2（Win7 不设置会握手失败）
        [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
    } catch {
        Write-Warn ('设置 TLS1.2 失败（.NET 版本过旧？）：' + $_.Exception.Message)
    }
    try {
        # 不能用 PowerShell 脚本块证书回调（TLS 线程无 Runspace 会报错），改用纯 .NET ICertificatePolicy；
        # 同时清空可能残留的脚本块回调（它的优先级高于 CertificatePolicy）
        [System.Net.ServicePointManager]::ServerCertificateValidationCallback = $null
        if (-not ('LMonitorServerTrustAllCerts' -as [type])) {
            Add-Type -TypeDefinition 'using System.Net; using System.Security.Cryptography.X509Certificates; public class LMonitorServerTrustAllCerts : ICertificatePolicy { public bool CheckValidationResult(ServicePoint s, X509Certificate c, WebRequest r, int p) { return true; } }' -ErrorAction Stop
        }
        [System.Net.ServicePointManager]::CertificatePolicy = New-Object LMonitorServerTrustAllCerts
        Invoke-WebRequest -Uri $downloadUrl -OutFile $ProbePath -UseBasicParsing -TimeoutSec 30 -ErrorAction Stop
    } catch {
        Fail ('探针下载失败：' + $_.Exception.Message + '。请把 lmonitorserver-probe.ps1 放到本脚本同目录后重试。')
    }
}

if (-not (Test-Path -LiteralPath $ProbePath)) {
    Fail ('探针文件不存在：' + $ProbePath)
}
$probeItem = Get-Item -LiteralPath $ProbePath -ErrorAction SilentlyContinue
if (-not $probeItem -or $probeItem.Length -le 0) {
    Fail ('探针文件为空：' + $ProbePath)
}
$probeText = ''
try {
    $probeText = [System.IO.File]::ReadAllText($ProbePath)
} catch {
    Fail ('读取探针文件失败：' + $_.Exception.Message)
}
if ($probeText -notmatch 'api/ingest') {
    Fail '文件校验失败：不是 LMonitorServer 探针（缺少 /api/ingest 标记）'
}
Write-Info ('探针已安装: ' + $ProbePath)

# ---------------------------------------------------------------- 4) 配置文件 + ACL
$confLines = @(
    '# LMonitorServer 探针配置（由 install.ps1 生成；手工修改后需重新启动计划任务 LMonitorServerProbe 生效）',
    ('SERVER=' + $Server),
    ('KEY=' + $Key),
    ('INTERVAL=' + $Interval)
)
try {
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($ConfPath, (($confLines -join "`r`n") + "`r`n"), $utf8NoBom)
} catch {
    Fail ('写配置文件失败：' + $ConfPath + '：' + $_.Exception.Message)
}

# 关闭继承，只授予 SYSTEM(*S-1-5-18) 与 Administrators(*S-1-5-32-544) 读取权限。
# 用 SID 而不是名字：本地化 Windows 上 Administrators 显示名会变（如 Administratoren），SID 永远不变。
$aclOutput = & icacls.exe $ConfPath /inheritance:r /grant:r '*S-1-5-18:(R)' '*S-1-5-32-544:(R)' 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Warn ('icacls 设置配置文件权限失败（退出码 ' + $LASTEXITCODE + '），请手工执行: icacls "' + $ConfPath + '" /inheritance:r /grant:r "*S-1-5-18:(R)" "*S-1-5-32-544:(R)"')
} else {
    Write-Info ('配置已写入: ' + $ConfPath + '（仅 SYSTEM + Administrators 可读）')
}

if (-not (Test-Path -LiteralPath $LogPath)) {
    try { New-Item -ItemType File -Path $LogPath -Force -ErrorAction Stop | Out-Null } catch { }
}

# ---------------------------------------------------------------- 5) 计划任务命令
# 探针是无限循环常驻进程：只能 /SC ONSTART 开机拉起，不能配 /RI（重复间隔），否则会不断起新实例。
# 重定向必须走 cmd 包装：任务计划直接执行 powershell.exe 时无法解释 ">> ... 2>&1"。
# 注意：$InstallDir 为 C:\ProgramData\LMonitorServer（无空格），因此内层命令不需要再套引号，
#       这样也避开了 schtasks /TR 里嵌双引号的转义地狱。
# 安全：计划任务命令行里**不写密钥**，探针启动后从 probe.conf 读取 KEY。
# 原因：schtasks /Query /V 能看到完整 /TR，明文密钥会暴露给任何本地管理员。
$innerCommand = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ' +
    $ProbePath + ' -Server ' + $Server + ' -Interval ' + $Interval
$taskCommand = 'cmd.exe /c ' + $innerCommand + ' >> ' + $LogPath + ' 2>&1'
# 出错提示里回显的命令必须把密钥打码，避免明文落进部署日志
$maskedCommand = $taskCommand.Replace($Key, $MaskedKey)

function Remove-OldTask {
    # 幂等：先结束再删除，任务不存在时 schtasks 会失败，忽略即可
    & schtasks.exe /End /TN $TaskName 2>$null | Out-Null
    & schtasks.exe /Delete /TN $TaskName /F 2>$null | Out-Null
    return $true
}

function New-TaskBySchTasks {
    # schtasks 是 Win7 起最通用的注册方式，/RU SYSTEM + /RL HIGHEST 以 SYSTEM 最高权限常驻
    if ($taskCommand.Length -ge $SchTasksMaxCmdLength) {
        Write-Warn ('命令行长度 ' + $taskCommand.Length + ' 超过 schtasks 上限 ' + $SchTasksMaxCmdLength + ' 字符，改用 Register-ScheduledTask')
        return $false
    }
    # 注意不能叫 $args（PowerShell 自动变量），否则会被静默覆盖
    $taskArgs = @(
        '/Create', '/TN', $TaskName, '/SC', 'ONSTART', '/RU', 'SYSTEM', '/RL', 'HIGHEST',
        '/TR', $taskCommand, '/F'
    )
    $output = & schtasks.exe @taskArgs 2>$null
    $code = $LASTEXITCODE
    if ($code -eq 0) { return $true }
    Write-Warn ('schtasks 创建失败（退出码 ' + $code + '）：' + (($output | Out-String).Trim()))
    return $false
}

function New-TaskByModule {
    # 回退：ScheduledTasks 模块（Win8 / Server 2012+）；Win7 上没有该模块，会直接返回失败
    if (-not (Get-Command -Name 'Register-ScheduledTask' -ErrorAction SilentlyContinue)) {
        Write-Warn '当前系统没有 Register-ScheduledTask（Windows 7 无 ScheduledTasks 模块），无法回退'
        return $false
    }
    try {
        $action = New-ScheduledTaskAction -Execute 'cmd.exe' `
            -Argument ('/c ' + $innerCommand + ' >> ' + $LogPath + ' 2>&1')
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $principalObject = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
            -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
        $description = ('LMonitorServer 探针（每 ' + $Interval + ' 秒上报一次）')
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
            -Principal $principalObject -Settings $settings `
            -Description $description -Force -ErrorAction Stop | Out-Null
        return $true
    } catch {
        Write-Warn ('Register-ScheduledTask 失败：' + $_.Exception.Message)
        return $false
    }
}

function Disable-TaskTimeLimit {
    # schtasks /Create 默认给任务加 "运行超过 72 小时则停止"（ExecutionTimeLimit=P3D）。
    # 探针是常驻进程，且任务只在 ONSTART 触发，一旦被按时长杀掉就不会自动重启，必须改成"无限制"。
    # Win8 / Server 2012+ 有 ScheduledTasks 模块可直接改；Win7 没有该模块，只能提示用 XML 重建。
    if (-not (Get-Command -Name 'Set-ScheduledTask' -ErrorAction SilentlyContinue)) {
        Write-Warn '当前系统没有 Set-ScheduledTask（Windows 7），schtasks 创建的任务默认 72 小时后会被停止；如需彻底放开，请用 schtasks /Create /XML 并在 <Settings> 中写 <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>'
        return $false
    }
    try {
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
        Set-ScheduledTask -TaskName $TaskName -Settings $settings -ErrorAction Stop | Out-Null
        Write-Info '已将计划任务执行时长限制改为"无限制"（避免 72 小时后被系统停止）'
        return $true
    } catch {
        Write-Warn ('设置任务执行时长限制失败：' + $_.Exception.Message)
        return $false
    }
}

Remove-OldTask | Out-Null
Write-Info ('已清理旧计划任务: ' + $TaskName + '（若存在）')

# schtasks /End 结束的是任务主进程（cmd.exe），个别 Windows 版本会留下 powershell 子进程；
# 按命令行特征清掉残留探针，避免重装后两个实例同时上报（重复数据）。
try {
    $orphans = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" -ErrorAction Stop |
        Where-Object { $_.CommandLine -and $_.CommandLine -like '*lmonitorserver-probe.ps1*' })
    foreach ($orphan in $orphans) {
        try { Stop-Process -Id ([int]$orphan.ProcessId) -Force -ErrorAction Stop } catch { }
    }
    if ($orphans.Count -gt 0) { Write-Info ('已结束残留探针进程: ' + $orphans.Count + ' 个') }
} catch {
    # 无 Get-CimInstance（WMF 2.0）或查询失败时跳过，不影响后续安装
}

$created = New-TaskBySchTasks
if ($created) {
    Disable-TaskTimeLimit | Out-Null
} else {
    Write-Info '回退到 Register-ScheduledTask 注册计划任务'
    $created = New-TaskByModule
}
if (-not $created) {
    Fail ('计划任务注册失败：schtasks 与 Register-ScheduledTask 均未成功。请手工执行: ' + $maskedCommand)
}
Write-Info ('计划任务已注册: ' + $TaskName + '（ONSTART / SYSTEM / HIGHEST）')

# ---------------------------------------------------------------- 6) 立即启动
$runOutput = & schtasks.exe /Run /TN $TaskName 2>$null
$runCode = $LASTEXITCODE
if ($runCode -ne 0) {
    if (Get-Command -Name 'Start-ScheduledTask' -ErrorAction SilentlyContinue) {
        try {
            Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
            Write-Info '计划任务已启动（Start-ScheduledTask）'
        } catch {
            Write-Warn ('启动计划任务失败：' + $_.Exception.Message + '（重启后会自动启动）')
        }
    } else {
        $detail = ''
        try { $detail = (($runOutput | Out-String).Trim()) } catch { $detail = '' }
        Write-Warn ('启动计划任务失败（退出码 ' + $runCode + '）' + $detail + '，重启后会自动启动')
    }
} else {
    Write-Info '计划任务已启动'
}

# ---------------------------------------------------------------- 7) 结果输出
Write-Host ''
Write-Info '安装完成！'
Write-Info ('  探针文件:   ' + $ProbePath)
Write-Info ('  配置文件:   ' + $ConfPath)
Write-Info ('  日志位置:   ' + $LogPath)
Write-Info ('  计划任务:   ' + $TaskName)
Write-Host ''
Write-Info '日志说明: 计划任务通过 cmd 包装把探针的 stdout/stderr 重定向到日志，探针每轮日志写 stderr。'
Write-Info ('  跟踪日志:   Get-Content -LiteralPath ''' + $LogPath + ''' -Tail 50 -Wait')
Write-Info ('  状态查询:   schtasks /Query /TN ' + $TaskName + ' /V /FO LIST')
Write-Info ('  立即启动:   schtasks /Run /TN ' + $TaskName)
Write-Info ('  停止探针:   schtasks /End /TN ' + $TaskName)
Write-Info ('  卸载:       schtasks /End /TN ' + $TaskName + '; schtasks /Delete /TN ' + $TaskName + ' /F; Remove-Item -LiteralPath ''' + $InstallDir + ''' -Recurse -Force')
Write-Host ''
Write-Info '提示: 若日志出现 HTTP 401，说明密钥未在服务端登记或已轮换，用新的 -Key 重新执行本脚本即可。'
exit 0
