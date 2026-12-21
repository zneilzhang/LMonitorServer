#Requires -Version 3.0
<#
.SYNOPSIS
    LMonitorServer Windows 探针：每 5 秒采集一次本机指标并 POST 到服务端 /api/ingest（X-Probe-Key 头鉴权）。

.DESCRIPTION
    运行环境：Windows 7 / 10 / 11 与 Windows Server 2016+ 自带的 Windows PowerShell 5.1。
    不依赖 PowerShell 7，不依赖 python / curl / 任何外部程序，采集只用 CIM/WMI 与内置 cmdlet。
    上报 payload 严格遵守 docs/architecture.md 第 4.4 节冻结契约，字段名一字不差。

    采集来源：
      CPU 使用率  Win32_Processor.LoadPercentage（多路 CPU 取平均）
      CPU 型号    Win32_Processor.Name（截断 80 字符）
      CPU 厂家    Win32_Processor.Manufacturer（GenuineIntel -> Intel），取不到不输出
      CPU 架构    $env:PROCESSOR_ARCHITECTURE（AMD64 -> x86_64、ARM64 -> aarch64、x86 -> i386）
      核数        Win32_Processor.NumberOfLogicalProcessors 求和（逻辑核数）
      load        Windows 没有 loadavg：用「\System\Processor Queue Length / 100」+
                  「CPU% / 100 * 核数」估算 1 分钟负载，5/15 分钟用指数滑动近似。
                  这是近似值，口径与 Linux loadavg 不同，仅供曲线形状参考。
      内存        Win32_OperatingSystem.TotalVisibleMemorySize / FreePhysicalMemory（KB）
      运行时长    (Get-Date) - Win32_OperatingSystem.LastBootUpTime
      网速        Get-Counter '\Network Interface(*)\Bytes Received/sec' 与 'Bytes Sent/sec'
                  （跳过 isatap / Loopback / Teredo 伪接口），失败回退 Get-NetAdapterStatistics 差分
      进程 Top5   Get-Process 的 CPU 秒数（累计处理器时间）跨轮差分换算百分比，
                  首次无基线时用「累计秒数 / uptime」折算；按 CPU 降序取前 5
      静态信息    $env:COMPUTERNAME / Caption + Version / BuildNumber / Get-NetIPAddress

.PARAMETER Server
    服务端地址，如 https://192.0.2.10（末尾斜杠自动去掉）

.PARAMETER Key
    探针密钥（X-Probe-Key）。日志绝不会打印明文。

.PARAMETER Interval
    采集间隔秒，默认 5

.PARAMETER Conf
    配置文件路径，默认取脚本同目录 probe.conf（安装后即 C:\ProgramData\LMonitorServer\probe.conf）。
    命令行显式传入的 -Server/-Key/-Interval 优先级更高。

.PARAMETER Once
    只采集上报一轮就退出（自检用），同时把 payload 打到 stdout

.PARAMETER DryRun
    只打印 payload 不发送（常与 -Once 连用）

.EXAMPLE
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File lmonitorserver-probe.ps1 `
        -Server https://192.0.2.10 -Key <KEY> -Interval 5

.EXAMPLE
    powershell.exe -ExecutionPolicy Bypass -File lmonitorserver-probe.ps1 -Once -DryRun

.NOTES
    日志全部写 stderr（计划任务把 stderr 重定向进 C:\ProgramData\LMonitorServer\probe.log）。
    本文件以 UTF-8 with BOM 保存：Windows PowerShell 5.1 会把「无 BOM 的 .ps1」按本地
    ANSI 代码页解析，中文注释与日志会乱码；上报的 JSON 仍是 UTF-8 无 BOM。
#>
[CmdletBinding()]
param(
    [string]$Server = '',
    [string]$Key = '',
    [int]$Interval = 5,
    [string]$Conf = '',
    [switch]$Once,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- 常量与脚本级状态
$ProbeName = 'lmonitorserver-probe-windows'
# 探针版本（v2.0 可选上报字段 probe_version，服务端用于探针远程管理的版本对比）
$ProbeVersion = '2.0.0'
$Version = '1.0'
$IngestPath = '/api/ingest'
$HttpTimeoutSec = 10
$TopProcLimit = 5
$DefaultConf = 'C:\ProgramData\LMonitorServer\probe.conf'
$DefaultLog = 'C:\ProgramData\LMonitorServer\probe.log'
$OkLogIntervalSec = 300          # 常规"上报成功"日志节流，最多 5 分钟一行
$NetWarnIntervalSec = 300        # 网速采集失败告警节流，避免 5 秒一行刷爆日志
$script:PrevLoad = $null         # [负载1,负载5,负载15] 滑动状态
$script:NetWarnTs = $null        # 上次网速告警时间

# ---------------------------------------------------------------- 日志
function Write-Log {
    # 只写 stderr：计划任务用 cmd 的 ">> probe.log 2>&1" 收进日志文件。
    # 注意：调用方绝不允许把 $Key 拼进消息。
    param([string]$Message)
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $ProbeName, $Message
    try {
        [Console]::Error.WriteLine($line)
        return
    } catch {
        # 控制台句柄不可用（无窗口/句柄失效）时退化为直接追加日志文件
    }
    try {
        Add-Content -LiteralPath $DefaultLog -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
    } catch {
        # 日志彻底不可用也不能中断采集
    }
}

# ---------------------------------------------------------------- 通用小工具
function Round-Num {
    # 统一数值出口：过滤 NaN/Infinity/null，避免 ConvertTo-Json 直接炸掉整轮上报
    param($Value, [int]$Digits = 1)
    $number = 0.0
    try {
        if ($null -ne $Value) { $number = [double]$Value }
    } catch {
        return 0.0
    }
    if ([double]::IsNaN($number) -or [double]::IsInfinity($number)) { return 0.0 }
    return [math]::Round($number, $Digits)
}

function Limit-Text {
    param($Value, [int]$Max = 64)
    $text = ''
    if ($null -ne $Value) { $text = [string]$Value }
    if ($Max -gt 0 -and $text.Length -gt $Max) { return $text.Substring(0, $Max) }
    return $text
}

function Convert-CpuVendor {
    # 厂家归一化为人类可读名称：GenuineIntel -> Intel、AuthenticAMD -> AMD、Apple Silicon -> Apple、ARM -> ARM
    # 取不到/空串返回 ''，调用方据此整个 vendor 键不输出（服务端存 NULL）
    param($Value)
    $text = ''
    if ($null -ne $Value) { $text = ([string]$Value).Trim() }
    if (-not $text) { return '' }
    $lower = $text.ToLowerInvariant()
    if ($lower.Contains('intel')) { return 'Intel' }
    if ($lower.Contains('amd')) { return 'AMD' }
    if ($lower.Contains('apple')) { return 'Apple' }
    if ($lower.Contains('arm') -or $lower.Contains('aarch64') -or $lower.Contains('arm64')) { return 'ARM' }
    return (Limit-Text $text 32)
}

function Convert-CpuArch {
    # 架构归一化：AMD64 -> x86_64、ARM64 -> aarch64、x86 -> i386（其余小写原样，最长 32）
    # 32 位 PowerShell 跑在 64 位系统上时 PROCESSOR_ARCHITECTURE 是 x86，
    # 此时优先取 PROCESSOR_ARCHITEW6432，避免把 x64 机器误报成 i386。
    $raw = [string]$env:PROCESSOR_ARCHITECTURE
    $wow64 = [string]$env:PROCESSOR_ARCHITEW6432
    if ($wow64) { $raw = $wow64 }
    $text = $raw.Trim().ToLowerInvariant()
    if (-not $text) { return '' }
    switch ($text) {
        'amd64'   { return 'x86_64' }
        'x86_64'  { return 'x86_64' }
        'arm64'   { return 'aarch64' }
        'aarch64' { return 'aarch64' }
        'x86'     { return 'i386' }
        'i386'    { return 'i386' }
        default   { return (Limit-Text $text 32) }
    }
}

function Get-UnixTime {
    # 不用 [DateTimeOffset]::ToUnixTimeSeconds（.NET 4.6+ 才有），Win7 上可能没有
    $epoch = [datetime]::SpecifyKind([datetime]'1970-01-01', [System.DateTimeKind]::Utc)
    return [int64][math]::Round(([datetime]::UtcNow - $epoch).TotalSeconds)
}

function ConvertTo-Prefix {
    # 点分十进制掩码 -> 前缀长度（ipconfig 回退路径用）
    param([string]$Mask)
    if (-not $Mask) { return 32 }
    $parts = $Mask.Split('.')
    if ($parts.Count -ne 4) { return 32 }
    $bits = 0
    foreach ($part in $parts) {
        $octet = 0
        if (-not [int]::TryParse($part, [ref]$octet)) { return 32 }
        if ($octet -lt 0 -or $octet -gt 255) { return 32 }
        $binary = [Convert]::ToString($octet, 2)
        foreach ($ch in $binary.ToCharArray()) {
            if ($ch -eq '1') { $bits++ }
        }
    }
    return $bits
}

# ---------------------------------------------------------------- 配置
function Read-Conf {
    # 解析 KEY=VALUE 文本（install.ps1 生成，兼容单/双引号与 # 注释）
    param([string]$Path)
    $result = @{}
    if (-not $Path) { return $result }
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return $result }
        foreach ($line in @(Get-Content -LiteralPath $Path -Encoding UTF8 -ErrorAction Stop)) {
            $text = ([string]$line).Trim()
            if (-not $text) { continue }
            if ($text.StartsWith('#')) { continue }
            $index = $text.IndexOf('=')
            if ($index -lt 1) { continue }
            $name = $text.Substring(0, $index).Trim().ToUpperInvariant()
            $value = $text.Substring($index + 1).Trim()
            if ($value.Length -ge 2) {
                $first = $value.Substring(0, 1)
                $last = $value.Substring($value.Length - 1, 1)
                if (($first -eq '"' -and $last -eq '"') -or ($first -eq "'" -and $last -eq "'")) {
                    $value = $value.Substring(1, $value.Length - 2)
                }
            }
            if ($name) { $result[$name] = $value }
        }
    } catch {
        Write-Log ('读取配置失败：' + $Path + '：' + $_.Exception.Message)
    }
    return $result
}

# ---------------------------------------------------------------- CIM/WMI 兼容层
function Get-CimSafe {
    # PS 3.0+ 用 Get-CimInstance；WMF 2.0（Win7 未升级）没有该 cmdlet 时退回 Get-WmiObject
    param([Parameter(Mandatory = $true)][string]$ClassName)
    if (Get-Command -Name 'Get-CimInstance' -ErrorAction SilentlyContinue) {
        return @(Get-CimInstance -ClassName $ClassName -ErrorAction Stop)
    }
    return @(Get-WmiObject -Class $ClassName -ErrorAction Stop)
}

function Convert-BootTime {
    # Get-CimInstance 给 DateTime；Get-WmiObject 给 DMTF 字符串（20251212080000.500000+480）
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [datetime]) { return $Value }
    try {
        return [System.Management.ManagementDateTimeConverter]::ToDateTime([string]$Value)
    } catch {
        return $null
    }
}

# ---------------------------------------------------------------- 静态信息
function Get-StaticInfo {
    $info = @{
        Hostname  = [string]$env:COMPUTERNAME
        Os        = 'Windows'
        Kernel    = 'unknown'
        CpuModel  = 'unknown'
        CpuVendor = ''
        CpuArch   = ''
        Cores     = 1
        BootTime  = (Get-Date)
    }
    if (-not $info.Hostname) { $info.Hostname = 'unknown' }

    try {
        $os = @(Get-CimSafe 'Win32_OperatingSystem') | Select-Object -First 1
        if ($os) {
            $caption = ([string]$os.Caption).Trim()
            $version = ([string]$os.Version).Trim()
            if ($caption) {
                $info.Os = ($caption + ' ' + $version).Trim()
            } elseif ($version) {
                $info.Os = ('Windows ' + $version)
            }
            if ($info.Os.Length -gt 120) { $info.Os = $info.Os.Substring(0, 120) }
            $build = ([string]$os.BuildNumber).Trim()
            if ($build) { $info.Kernel = $build }
            $boot = Convert-BootTime $os.LastBootUpTime
            if ($boot) { $info.BootTime = $boot }
        }
    } catch {
        Write-Log ('读取操作系统信息失败：' + $_.Exception.Message)
    }

    $cores = 0
    $model = ''
    $vendor = ''
    try {
        foreach ($cpu in @(Get-CimSafe 'Win32_Processor')) {
            try {
                $value = [int]$cpu.NumberOfLogicalProcessors
                if ($value -gt 0) { $cores += $value }
            } catch {
                # 个别平台的该字段可能为空，交给下面的兜底
            }
            if (-not $model) {
                $name = ([string]$cpu.Name).Trim()
                if ($name) { $model = $name }
            }
            if (-not $vendor) {
                # Manufacturer 形如 GenuineIntel / AuthenticAMD；为空则保持 ''，payload 不输出 vendor
                $manufacturer = ''
                try { $manufacturer = ([string]$cpu.Manufacturer).Trim() } catch { $manufacturer = '' }
                if ($manufacturer) { $vendor = Convert-CpuVendor $manufacturer }
            }
        }
    } catch {
        Write-Log ('读取 CPU 静态信息失败：' + $_.Exception.Message)
    }
    if ($cores -le 0) { $cores = [int][Environment]::ProcessorCount }
    if ($cores -le 0) { $cores = 1 }
    $info.Cores = $cores
    if ($model) { $info.CpuModel = (Limit-Text $model 80) }
    if ($vendor) { $info.CpuVendor = $vendor }
    $info.CpuArch = Convert-CpuArch
    return $info
}

# ---------------------------------------------------------------- 动态采集
function Get-CpuPercent {
    # Win32_Processor.LoadPercentage 是 WMI 的瞬时采样（内部约 1 秒窗口），多路 CPU 取平均
    $samples = @()
    try {
        foreach ($cpu in @(Get-CimSafe 'Win32_Processor')) {
            if ($null -ne $cpu.LoadPercentage) { $samples += [double]$cpu.LoadPercentage }
        }
    } catch {
        Write-Log ('读取 CPU 使用率失败：' + $_.Exception.Message)
    }
    if ($samples.Count -eq 0) { return 0.0 }
    $average = ($samples | Measure-Object -Average).Average
    return (Round-Num $average 1)
}

function Get-OsSnapshot {
    # 每轮刷新：内存总量/可用量、开机时间（用于 uptime）
    param([datetime]$FallbackBootTime)
    $snapshot = @{
        TotalMemKb     = [int64]0
        FreeMemKb      = [int64]0
        UptimeSeconds  = [int64]0
    }
    try {
        $os = @(Get-CimSafe 'Win32_OperatingSystem') | Select-Object -First 1
        if ($os) {
            try { $snapshot.TotalMemKb = [int64]$os.TotalVisibleMemorySize } catch { $snapshot.TotalMemKb = [int64]0 }
            try { $snapshot.FreeMemKb = [int64]$os.FreePhysicalMemory } catch { $snapshot.FreeMemKb = [int64]0 }
            $boot = Convert-BootTime $os.LastBootUpTime
            if (-not $boot) { $boot = $FallbackBootTime }
            if ($boot) {
                $seconds = ((Get-Date) - $boot).TotalSeconds
                if ($seconds -gt 0) { $snapshot.UptimeSeconds = [int64][math]::Round($seconds) }
            }
        }
    } catch {
        Write-Log ('读取内存/运行时长失败：' + $_.Exception.Message)
    }
    if ($snapshot.TotalMemKb -lt 0) { $snapshot.TotalMemKb = [int64]0 }
    if ($snapshot.FreeMemKb -lt 0) { $snapshot.FreeMemKb = [int64]0 }
    if ($snapshot.UptimeSeconds -lt 0) { $snapshot.UptimeSeconds = [int64]0 }
    return $snapshot
}

function Get-MemInfo {
    # used = total - free；free 即 Windows 的"可用物理内存"（FreePhysicalMemory）
    param([int64]$TotalKb, [int64]$FreeKb)
    if ($TotalKb -lt 0) { $TotalKb = [int64]0 }
    if ($FreeKb -lt 0) { $FreeKb = [int64]0 }
    if ($FreeKb -gt $TotalKb) { $FreeKb = $TotalKb }
    $availKb = $FreeKb
    $usedKb = $TotalKb - $availKb
    if ($usedKb -lt 0) { $usedKb = [int64]0 }
    $percent = 0.0
    if ($TotalKb -gt 0) { $percent = Round-Num (([double]$usedKb * 100.0) / [double]$TotalKb) 1 }
    return @{ TotalKb = $TotalKb; UsedKb = $usedKb; AvailKb = $availKb; Percent = $percent }
}

function Get-LoadEstimate {
    # Windows 没有 loadavg。近似算法（注释即口径说明）：
    #   处于运行态的核数 ≈ CPU% / 100 * 核数
    #   排队长度近似"就绪但没拿到 CPU 的线程数"，除以 100 折算到与负载同量级
    #   load1 = 排队长度/100 + 运行核数
    # 5/15 分钟用指数滑动近似内核的衰减平均（权重 0.3 / 0.1），因此三者不是真实 loadavg。
    param([double]$Percent, [int]$Cores)
    $queue = -1.0
    try {
        $sample = Get-Counter -Counter '\System\Processor Queue Length' -MaxSamples 1 -ErrorAction Stop
        $values = @()
        foreach ($item in @($sample.CounterSamples)) {
            try { $values += [double]$item.CookedValue } catch { }
        }
        if ($values.Count -gt 0) { $queue = ($values | Measure-Object -Sum).Sum }
    } catch {
        # 性能计数器不可用（被禁用/计数器名被本地化）时回退为纯 CPU 口径
        $queue = -1.0
    }
    if ($Cores -lt 1) { $Cores = 1 }
    $running = ($Percent / 100.0) * [double]$Cores
    if ($queue -ge 0) {
        $load1 = ($queue / 100.0) + $running
    } else {
        $load1 = $running
    }
    if ($load1 -lt 0) { $load1 = 0.0 }
    $load5 = $load1
    $load15 = $load1
    if ($null -ne $script:PrevLoad) {
        $load5 = (0.7 * [double]$script:PrevLoad[1]) + (0.3 * $load1)
        $load15 = (0.9 * [double]$script:PrevLoad[2]) + (0.1 * $load1)
    }
    $script:PrevLoad = @($load1, $load5, $load15)
    return @((Round-Num $load1 2), (Round-Num $load5 2), (Round-Num $load15 2))
}

function Test-SkipNetInstance {
    # 跳过不会产生真实流量的伪接口实例
    param([string]$InstanceName)
    if (-not $InstanceName) { return $true }
    if ($InstanceName -match '(?i)isatap|loopback|teredo') { return $true }
    return $false
}

function Get-NetRate {
    # 返回 @{RxKbps;TxKbps;Source}，单位 kbps = bytes * 8 / 1000
    # 1) 首选性能计数器：/sec 计数器直接是瞬时字节速率，无需跨轮差分（一次调用取两个计数器，省一次 1 秒采样）
    # 2) 回退 Get-NetAdapterStatistics（Server 2012+/Win8+）：累计字节需要差分，基线存在 $State
    # 3) 两者都失败：返回 0 并把一条警告写到 stderr（300 秒节流）
    param([hashtable]$State)
    $result = @{ RxKbps = 0.0; TxKbps = 0.0; Source = '' }
    try {
        # 两个计数器一次取回：/sec 计数器需要 1 秒采样窗口，分两次调用会白等 1 秒
        $counterPaths = @(
            '\Network Interface(*)\Bytes Received/sec',
            '\Network Interface(*)\Bytes Sent/sec'
        )
        $samples = Get-Counter -Counter $counterPaths -MaxSamples 1 -ErrorAction Stop
        $rxBytes = 0.0
        $txBytes = 0.0
        foreach ($sample in @($samples.CounterSamples)) {
            if (Test-SkipNetInstance ([string]$sample.InstanceName)) { continue }
            $value = 0.0
            try { $value = [double]$sample.CookedValue } catch { continue }
            if ($value -lt 0) { continue }
            $path = [string]$sample.Path
            if ($path -like '*Bytes Received*') {
                $rxBytes += $value
            } else {
                $txBytes += $value
            }
        }
        $result.RxKbps = Round-Num (($rxBytes * 8.0) / 1000.0) 1
        $result.TxKbps = Round-Num (($txBytes * 8.0) / 1000.0) 1
        $result.Source = 'counter'
    } catch {
        $result.Source = ''
    }

    if (-not $result.Source) {
        if (Get-Command -Name 'Get-NetAdapterStatistics' -ErrorAction SilentlyContinue) {
            try {
                $totalRx = 0.0
                $totalTx = 0.0
                foreach ($stat in @(Get-NetAdapterStatistics -ErrorAction Stop)) {
                    try { $totalRx += [double]$stat.ReceivedBytes } catch { }
                    try { $totalTx += [double]$stat.SentBytes } catch { }
                }
                $now = Get-Date
                $previousTs = $State['NetTs']
                $hasBaseline = ($previousTs -is [datetime]) -and $State.ContainsKey('NetRx') -and $State.ContainsKey('NetTx')
                if ($hasBaseline) {
                    $elapsed = ($now - $previousTs).TotalSeconds
                    if ($elapsed -gt 0) {
                        $rxDelta = $totalRx - [double]$State['NetRx']
                        $txDelta = $totalTx - [double]$State['NetTx']
                        if ($rxDelta -lt 0) { $rxDelta = 0.0 }   # 计数器清零/网卡重置不产生负速率
                        if ($txDelta -lt 0) { $txDelta = 0.0 }
                        $result.RxKbps = Round-Num ((($rxDelta * 8.0) / $elapsed) / 1000.0) 1
                        $result.TxKbps = Round-Num ((($txDelta * 8.0) / $elapsed) / 1000.0) 1
                        $result.Source = 'adapter'
                    }
                } else {
                    # 首轮没有差分基线，本轮按 0 上报，下一轮起即可得到速率
                    $result.Source = 'adapter-first'
                }
                $State['NetTs'] = $now
                $State['NetRx'] = $totalRx
                $State['NetTx'] = $totalTx
            } catch {
                Write-Log ('Get-NetAdapterStatistics 采集失败：' + $_.Exception.Message)
            }
        }
    }

    if (-not $result.Source) {
        $now = Get-Date
        $shouldWarn = $true
        if ($script:NetWarnTs -is [datetime]) {
            if (($now - $script:NetWarnTs).TotalSeconds -lt $NetWarnIntervalSec) { $shouldWarn = $false }
        }
        if ($shouldWarn) {
            Write-Log '网速采集失败（性能计数器与网卡统计都不可用），本轮 rx/tx 按 0 上报'
            $script:NetWarnTs = $now
        }
    }
    return $result
}

function Get-IpList {
    # -> @("以太网 (192.168.1.5/24)", ...)，跳过 127.0.0.1
    $ips = New-Object System.Collections.ArrayList
    $seen = @{}
    if (Get-Command -Name 'Get-NetIPAddress' -ErrorAction SilentlyContinue) {
        try {
            foreach ($addr in @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop)) {
                $ip = ([string]$addr.IPAddress).Trim()
                if (-not $ip) { continue }
                if ($ip.StartsWith('127.')) { continue }
                $alias = ([string]$addr.InterfaceAlias).Trim()
                if (-not $alias) { $alias = [string]$addr.InterfaceIndex }
                $prefix = 32
                try {
                    $prefixValue = [int]$addr.PrefixLength
                    if ($prefixValue -ge 0 -and $prefixValue -le 32) { $prefix = $prefixValue }
                } catch {
                    $prefix = 32
                }
                $item = '{0} ({1}/{2})' -f $alias, $ip, $prefix
                if (-not $seen.ContainsKey($item)) {
                    $seen[$item] = 1
                    [void]$ips.Add($item)
                }
            }
        } catch {
            Write-Log ('Get-NetIPAddress 失败，改用 ipconfig 解析：' + $_.Exception.Message)
        }
    }

    if ($ips.Count -eq 0) {
        # 回退：解析 ipconfig。中英文系统标签不同，因此靠 "IPv4" 关键字识别地址行，
        # 靠掩码值（255.x / 0.0.0.0）识别紧随其后的子网掩码行；适配器名取最近一个以冒号结尾的头行。
        try {
            $alias = ''
            $pendingIp = ''
            foreach ($line in @(ipconfig.exe 2>$null)) {
                $text = [string]$line
                if (-not $text) { continue }
                if ($text -match '^(\S.*?):\s*$') {
                    $alias = $Matches[1].Trim()
                    $pendingIp = ''
                    continue
                }
                if ($text -notmatch ':\s*(\d{1,3}(?:\.\d{1,3}){3})\s*$') { continue }
                $value = $Matches[1]
                $isAddressLine = ($text -match 'IPv4')
                if ($isAddressLine) {
                    if (-not $value.StartsWith('127.')) { $pendingIp = $value }
                    continue
                }
                if (-not $pendingIp) { continue }
                $isMask = $value.StartsWith('255.') -or $value -eq '0.0.0.0'
                if (-not $isMask) { continue }
                $item = '{0} ({1}/{2})' -f $alias, $pendingIp, (ConvertTo-Prefix $value)
                if (-not $seen.ContainsKey($item)) {
                    $seen[$item] = 1
                    [void]$ips.Add($item)
                }
                $pendingIp = ''
            }
        } catch {
            Write-Log ('ipconfig 解析失败：' + $_.Exception.Message)
        }
    }
    return @($ips)
}

function Get-ProcessTop {
    # 契约 procs 字段：按 CPU 降序 Top5。
    # cpu 百分比：优先用「本轮累计 CPU 秒数 - 上轮累计 CPU 秒数」/ 间隔，得到近似瞬时占用；
    #             首轮无基线时用「累计 CPU 秒数 / uptime_seconds」折算（进程生命周期均值）。
    #             两者都是近似值，上限钳到 100*核数（多线程进程可以超过单核 100%）。
    # mem 百分比：WorkingSet64 / 物理内存总量。
    # user：Get-Process -IncludeUserName（需要管理员），失败时退回 $env:USERNAME。
    # state：Windows 无 ps 的 STAT，统一给 "S"（契约要求非空字符串）。
    param(
        [hashtable]$State,
        [int64]$UptimeSeconds,
        [int64]$TotalMemKb,
        [int]$Cores,
        [int]$Limit = 5
    )
    $now = Get-Date
    $processList = @()
    $withUser = $false
    try {
        $processList = @(Get-Process -IncludeUserName -ErrorAction Stop)
        $withUser = $true
    } catch {
        try {
            $processList = @(Get-Process -ErrorAction Stop)
        } catch {
            $processList = @()
        }
    }

    $previousCpu = $State['ProcCpu']
    $previousTs = $State['ProcTs']
    $elapsed = 0.0
    if ($previousTs -is [datetime]) { $elapsed = ($now - $previousTs).TotalSeconds }
    if ($Cores -lt 1) { $Cores = 1 }
    $maxCpu = 100.0 * [double]$Cores
    $totalBytes = [double]$TotalMemKb * 1024.0
    $currentCpu = @{}
    $items = New-Object System.Collections.ArrayList

    foreach ($process in $processList) {
        $processId = 0
        try { $processId = [int]$process.Id } catch { continue }
        if ($processId -le 0) { continue }   # 跳过 Idle/System Idle Process（pid 0）

        $cpuSeconds = 0.0
        $hasCpu = $false
        try {
            if ($null -ne $process.CPU) {
                $cpuSeconds = [double]$process.CPU
                $hasCpu = $true
            }
        } catch {
            $hasCpu = $false
        }
        if (-not $hasCpu) {
            # 个别进程没有 CPU 属性（或已退出），退回累计处理器时间
            try {
                $cpuSeconds = [double]$process.TotalProcessorTime.TotalSeconds
                $hasCpu = $true
            } catch {
                $cpuSeconds = 0.0
            }
        }
        if ($cpuSeconds -lt 0) { $cpuSeconds = 0.0 }
        $currentCpu[$processId] = $cpuSeconds

        $cpuPercent = 0.0
        if ($previousCpu -and $previousCpu.ContainsKey($processId) -and $elapsed -gt 0) {
            $delta = $cpuSeconds - [double]$previousCpu[$processId]
            if ($delta -lt 0) { $delta = 0.0 }
            $cpuPercent = ($delta / $elapsed) * 100.0
        } elseif ($UptimeSeconds -gt 0) {
            $cpuPercent = ($cpuSeconds / [double]$UptimeSeconds) * 100.0
        }
        if ($cpuPercent -lt 0) { $cpuPercent = 0.0 }
        if ($cpuPercent -gt $maxCpu) { $cpuPercent = $maxCpu }

        $memPercent = 0.0
        if ($totalBytes -gt 0) {
            try { $memPercent = ([double]$process.WorkingSet64 / $totalBytes) * 100.0 } catch { $memPercent = 0.0 }
        }
        if ($memPercent -lt 0) { $memPercent = 0.0 }

        $name = ''
        try { $name = [string]$process.ProcessName } catch { $name = '' }
        $path = ''
        try { $path = [string]$process.Path } catch { $path = '' }   # 受保护进程取不到 Path，允许为空
        $user = ''
        if ($withUser) {
            try { $user = [string]$process.UserName } catch { $user = '' }
        }
        if (-not $user) { $user = [string]$env:USERNAME }

        $item = [pscustomobject][ordered]@{
            pid   = [int]$processId
            name  = (Limit-Text $name 64)
            cmd   = (Limit-Text $path 200)
            user  = (Limit-Text $user 32)
            cpu   = (Round-Num $cpuPercent 1)
            mem   = (Round-Num $memPercent 1)
            state = 'S'
        }
        [void]$items.Add($item)
    }

    $State['ProcCpu'] = $currentCpu
    $State['ProcTs'] = $now
    return @($items | Sort-Object -Property cpu -Descending | Select-Object -First $Limit)
}

# ---------------------------------------------------------------- TCP 连接采集（v1.6 正/反链图）
function Get-TcpConnections {
    param([int]$Limit = 100)
    # 采集当前 ESTABLISHED TCP 连接，按 (对端IP, 方向) 聚合；本机监听端口上的连接视为 in（反向），其余为 out（正向）
    $result = @()
    try {
        $listen = @{}
        foreach ($c in @(Get-NetTCPConnection -State Listen -ErrorAction Stop)) {
            try { $listen[[int]$c.LocalPort] = $true } catch { }
        }
        $agg = @{}
        foreach ($c in @(Get-NetTCPConnection -State Established -ErrorAction Stop)) {
            $peer = [string]$c.RemoteAddress
            if ([string]::IsNullOrWhiteSpace($peer)) { continue }
            if ($peer -eq '127.0.0.1' -or $peer -eq '::1' -or $peer -eq '0.0.0.0' -or $peer -eq '::') { continue }
            if ($peer -like '169.254.*' -or $peer -like 'fe80:*') { continue }
            if ($peer -like '::ffff:*') {
                $m = [System.Net.IPAddress]::Parse($peer)
                if ($m.IsIPv4MappedToIPv6) { $peer = $m.MapToIPv4().ToString() }
            }
            $localPort = [int]$c.LocalPort
            $peerPort = [int]$c.RemotePort
            $dir = 'out'
            if ($listen.ContainsKey($localPort)) { $dir = 'in' }
            $key = $peer + '|' + $dir
            if (-not $agg.ContainsKey($key)) {
                $agg[$key] = [ordered]@{ peer_ip = $peer; direction = $dir; connections = 0; ports = @() }
            }
            $agg[$key].connections = [int]$agg[$key].connections + 1
            $pair = ('{0}->{1}' -f $localPort, $peerPort)
            if ($agg[$key].ports.Count -lt 3 -and $agg[$key].ports -notcontains $pair) {
                $agg[$key].ports += $pair
            }
        }
        $sorted = @($agg.Values | Sort-Object -Property @{Expression = { $_.connections }; Descending = $true }, @{Expression = { $_.peer_ip }; Descending = $false })
        foreach ($it in ($sorted | Select-Object -First $Limit)) {
            $result += [ordered]@{
                peer_ip     = [string]$it.peer_ip
                direction   = [string]$it.direction
                connections = [int]$it.connections
                ports       = [string]::Join(',', @($it.ports))
            }
        }
    } catch {
        Write-Log ('采集 TCP 连接失败（忽略）：' + $_.Exception.Message)
    }
    return @($result)
}

# ---------------------------------------------------------------- 组装 payload（契约 4.4）
function New-Payload {
    param($Static, [hashtable]$State)
    $cores = [int]$Static.Cores
    if ($cores -lt 1) { $cores = 1 }

    $cpuPercent = Get-CpuPercent
    $load = Get-LoadEstimate -Percent $cpuPercent -Cores $cores
    $osSnapshot = Get-OsSnapshot -FallbackBootTime $Static.BootTime
    $mem = Get-MemInfo -TotalKb $osSnapshot.TotalMemKb -FreeKb $osSnapshot.FreeMemKb
    $net = Get-NetRate -State $State
    $procs = Get-ProcessTop -State $State -UptimeSeconds $osSnapshot.UptimeSeconds `
        -TotalMemKb $mem.TotalKb -Cores $cores -Limit $TopProcLimit
    $ips = Get-IpList
    $connections = Get-TcpConnections -Limit 100

    # cpu 段：model/vendor/arch 同级；vendor/arch 取不到时整个键不输出（服务端存 NULL）
    $cpuNode = [ordered]@{
        model = [string]$Static.CpuModel
    }
    if ($Static.CpuVendor) { $cpuNode['vendor'] = [string]$Static.CpuVendor }
    if ($Static.CpuArch) { $cpuNode['arch'] = [string]$Static.CpuArch }
    $cpuNode['cores'] = [int]$cores
    $cpuNode['percent'] = [double]$cpuPercent
    $cpuNode['load'] = @([double]$load[0], [double]$load[1], [double]$load[2])

    # [ordered] 保证字段顺序与 4.4 节示例一致（JSON 对象顺序无语义，但便于人工比对）
    # 整数型字段显式 [int64]，否则 ConvertTo-Json 可能输出 1.6384E7 这类格式导致服务端校验失败
    return [ordered]@{
        hostname       = [string]$Static.Hostname
        os             = [string]$Static.Os
        kernel         = [string]$Static.Kernel
        ips            = @($ips)
        uptime_seconds = [int64]$osSnapshot.UptimeSeconds
        ts             = (Get-UnixTime)
        cpu            = $cpuNode
        mem            = [ordered]@{
            total_kb = [int64]$mem.TotalKb
            used_kb  = [int64]$mem.UsedKb
            avail_kb = [int64]$mem.AvailKb
            percent  = [double]$mem.Percent
        }
        net            = [ordered]@{
            rx_kbps = [double]$net.RxKbps
            tx_kbps = [double]$net.TxKbps
        }
        procs          = @($procs)
        connections    = @($connections)
        probe_version  = [string]$ProbeVersion
    }
}

# ---------------------------------------------------------------- HTTPS / 上报
function Initialize-Http {
    # 1) 服务端是自签证书，按架构约定跳过证书校验
    #    不能用 PowerShell 脚本块回调（.NET 在线程池 TLS 线程调用时无 Runspace，会报
    #    「此线程中没有可用于运行脚本的运行空间」），改用 Add-Type 编译的纯 .NET ICertificatePolicy
    # 2) Win7 默认没有启用 TLS1.2，不显式打开会握手失败（.NET 4.5 以下没有 Tls12 枚举值，故 try/catch）
    try {
        [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
    } catch {
        Write-Log ('设置 TLS1.2 失败（.NET 版本过旧？）：' + $_.Exception.Message)
    }
    try {
        # 清空可能残留的 PowerShell 脚本块回调（优先级高于 CertificatePolicy，会触发无 Runspace 错误）
        [System.Net.ServicePointManager]::ServerCertificateValidationCallback = $null
        if (-not ('LMonitorServerTrustAllCerts' -as [type])) {
            Add-Type -TypeDefinition 'using System.Net; using System.Security.Cryptography.X509Certificates; public class LMonitorServerTrustAllCerts : ICertificatePolicy { public bool CheckValidationResult(ServicePoint s, X509Certificate c, WebRequest r, int p) { return true; } }' -ErrorAction Stop
        }
        [System.Net.ServicePointManager]::CertificatePolicy = New-Object LMonitorServerTrustAllCerts
    } catch {
        Write-Log ('设置跳过自签证书校验失败：' + $_.Exception.Message)
    }
    try {
        # 保证 -Once/-DryRun 打印到 stdout 的中文是 UTF-8
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    } catch {
        # 无控制台（计划任务隐藏窗口）时忽略
    }
}

function Send-Payload {
    # POST /api/ingest，异常不上抛，返回 @{Ok;Detail} 供调用方记录
    param([string]$Server, [string]$ProbeKey, [string]$Json)
    $uri = $Server + $IngestPath
    # UTF8.GetBytes 不追加 BOM，得到的就是 UTF-8 无 BOM 字节
    $body = [System.Text.Encoding]::UTF8.GetBytes($Json)
    try {
        $response = Invoke-RestMethod -Method Post -Uri $uri `
            -Headers @{ 'X-Probe-Key' = $ProbeKey } `
            -ContentType 'application/json; charset=utf-8' `
            -Body $body -TimeoutSec $HttpTimeoutSec -ErrorAction Stop
        $serverId = ''
        $responseTs = ''
        if ($null -ne $response) {
            try { $serverId = [string]$response.server_id } catch { $serverId = '' }
            try { $responseTs = [string]$response.ts } catch { $responseTs = '' }
        }
        return @{ Ok = $true; Detail = ('ok server_id=' + $serverId + ' ts=' + $responseTs) }
    } catch {
        $status = ''
        try {
            $webResponse = $_.Exception.Response
            if ($webResponse) { $status = 'HTTP ' + [int]$webResponse.StatusCode + ' ' }
        } catch {
            $status = ''
        }
        return @{ Ok = $false; Detail = (($status + $_.Exception.Message).Trim()) }
    }
}

# ---------------------------------------------------------------- 主流程
$confPath = $Conf
if (-not $confPath) {
    if ($PSScriptRoot) {
        $confPath = Join-Path $PSScriptRoot 'probe.conf'
    } else {
        $confPath = $DefaultConf
    }
}
$config = Read-Conf $confPath

if (-not $Server) { $Server = [string]$config['SERVER'] }
if (-not $Key) { $Key = [string]$config['KEY'] }
if (-not $PSBoundParameters.ContainsKey('Interval')) {
    $confInterval = 0
    if ([int]::TryParse([string]$config['INTERVAL'], [ref]$confInterval)) {
        if ($confInterval -gt 0) { $Interval = $confInterval }
    }
}
$Server = ([string]$Server).Trim()
$Key = ([string]$Key).Trim()
$Server = $Server.TrimEnd('/')

if (-not $Server) {
    Write-Log ('缺少服务端地址：请传 -Server 或在 {0} 中配置 SERVER' -f $confPath)
    exit 2
}
if (-not $Key) {
    Write-Log ('缺少探针密钥：请传 -Key 或在 {0} 中配置 KEY' -f $confPath)
    exit 2
}
if ($Interval -lt 1) { $Interval = 1 }

Initialize-Http
$staticInfo = Get-StaticInfo
$state = @{}
Write-Log ('探针启动：server={0} interval={1}s powershell={2} 配置={3}' -f $Server, $Interval, $PSVersionTable.PSVersion, $confPath)
Write-Log ('本机信息：hostname={0} os={1} kernel={2} cores={3} cpu={4}' -f `
    $staticInfo.Hostname, $staticInfo.Os, $staticInfo.Kernel, $staticInfo.Cores, $staticInfo.CpuModel)

$okLogTs = $null
while ($true) {
    try {
        $payload = New-Payload -Static $staticInfo -State $state
        # -InputObject 显式传入，避免把 [ordered] 字典当管道输入被展开
        $json = ConvertTo-Json -InputObject $payload -Compress -Depth 5
        if ($DryRun -or $Once) {
            try { [Console]::Out.WriteLine($json) } catch { Write-Output $json }
        }
        if (-not $DryRun) {
            $sendResult = Send-Payload -Server $Server -ProbeKey $Key -Json $json
            if ($sendResult.Ok) {
                $now = Get-Date
                $needLog = $true
                if ($okLogTs -is [datetime]) {
                    if (($now - $okLogTs).TotalSeconds -lt $OkLogIntervalSec) { $needLog = $false }
                }
                if ($needLog) {
                    Write-Log ('上报成功：' + $sendResult.Detail)
                    $okLogTs = $now
                }
            } else {
                Write-Log ('上报失败：' + $sendResult.Detail)
            }
        }
    } catch {
        # 单轮异常只跳过本轮，绝不中断常驻循环
        Write-Log ('采集异常（跳过本轮）：{0}: {1}' -f $_.Exception.GetType().Name, $_.Exception.Message)
    }
    if ($Once) { break }
    Start-Sleep -Seconds $Interval
}
exit 0
