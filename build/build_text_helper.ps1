# Build the public-SDK G98 controlled-input helper APK and standalone client dex.
# Usage: pwsh -File cloudphone/build/build_text_helper.ps1 [-OutputPath <apk>] [-ClientDexOutputPath <dex>]
param(
    [string]$OutputPath = "",
    [string]$ClientDexOutputPath = ""
)
$ErrorActionPreference = "Stop"
$buildRoot = $PSScriptRoot
$repoRoot = Split-Path -Parent $buildRoot
$g98Root = Split-Path -Parent $repoRoot
$jdk = Join-Path $g98Root "rtwork\jdk17\jdk-17.0.21+9\bin"
$env:JAVA_HOME = Split-Path -Parent $jdk
$env:PATH = "$jdk;$env:PATH"
$bt = Join-Path $g98Root "rtwork\sdk\build-tools\35.0.0"
$androidJar = Join-Path $g98Root "rtwork\sdk\platforms\android-35\android.jar"
$artifactDir = Join-Path $repoRoot "artifacts"
$work = Join-Path $artifactDir "texthelper-build"
if (-not $OutputPath) { $OutputPath = Join-Path $artifactDir "g98-texthelper.apk" }
if (-not $ClientDexOutputPath) { $ClientDexOutputPath = Join-Path $artifactDir "g98-textclient.dex" }
New-Item -ItemType Directory -Force -Path $artifactDir | Out-Null
if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
New-Item -ItemType Directory -Force -Path $work | Out-Null
$classes = Join-Path $work "classes"
$clientClasses = Join-Path $work "client-classes"
$dex = Join-Path $work "dex"
$clientDex = Join-Path $work "client-dex"
$gen = Join-Path $work "gen"
New-Item -ItemType Directory -Force -Path $classes,$clientClasses,$dex,$clientDex,$gen | Out-Null
$unsigned = Join-Path $work "unsigned.apk"
$signed = Join-Path $work "signed.apk"
$aligned = Join-Path $work "aligned.apk"
$compiledRes = Join-Path $work "compiled-res.zip"
$keystore = Join-Path $artifactDir "g98-texthelper-poc.keystore"
$appSources = @(Get-ChildItem -LiteralPath (Join-Path $buildRoot "texthelper\src") -Recurse -Filter "*.java" | ForEach-Object FullName)
$clientSources = @(Get-ChildItem -LiteralPath (Join-Path $buildRoot "textclient\src") -Recurse -Filter "*.java" | ForEach-Object FullName)
if ($appSources.Count -eq 0) { throw "No helper Java sources found" }
if ($clientSources.Count -eq 0) { throw "No text-client Java sources found" }

& (Join-Path $bt "aapt2.exe") compile --dir (Join-Path $buildRoot "texthelper\res") -o $compiledRes
if ($LASTEXITCODE -ne 0) { throw "aapt2 compile failed ($LASTEXITCODE)" }
& (Join-Path $bt "aapt2.exe") link -o $unsigned -I $androidJar --manifest (Join-Path $buildRoot "texthelper\AndroidManifest.xml") --java $gen $compiledRes
if ($LASTEXITCODE -ne 0) { throw "aapt2 link failed ($LASTEXITCODE)" }
$generated = @(Get-ChildItem -LiteralPath $gen -Recurse -Filter "*.java" | ForEach-Object FullName)
$allAppSources = @($appSources + $generated)
& (Join-Path $jdk "javac.exe") -encoding UTF-8 -source 8 -target 8 -Xlint:-options -classpath $androidJar -d $classes @allAppSources
if ($LASTEXITCODE -ne 0) { throw "javac failed ($LASTEXITCODE)" }
$classFiles = @(Get-ChildItem -LiteralPath $classes -Recurse -Filter "*.class" | ForEach-Object FullName)
& (Join-Path $jdk "java.exe") -cp (Join-Path $bt "lib\d8.jar") com.android.tools.r8.D8 --release --lib $androidJar --min-api 26 --output $dex @classFiles
if ($LASTEXITCODE -ne 0) { throw "d8 failed ($LASTEXITCODE)" }
& (Join-Path $jdk "jar.exe") uf $unsigned -C $dex "classes.dex"
if ($LASTEXITCODE -ne 0) { throw "jar update failed ($LASTEXITCODE)" }
& (Join-Path $bt "zipalign.exe") -p -f 4 $unsigned $aligned
if ($LASTEXITCODE -ne 0) { throw "zipalign failed ($LASTEXITCODE)" }
if (-not (Test-Path -LiteralPath $keystore)) {
    & (Join-Path $jdk "keytool.exe") -genkeypair -keystore $keystore -storepass "android" -keypass "android" -alias "g98texthelper" -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=G98 PoC, OU=PoC, O=G98, L=Local, ST=Local, C=CN" -noprompt
    if ($LASTEXITCODE -ne 0) { throw "keytool failed ($LASTEXITCODE)" }
}
& (Join-Path $bt "apksigner.bat") sign --ks $keystore --ks-pass "pass:android" --key-pass "pass:android" --out $OutputPath $aligned
if ($LASTEXITCODE -ne 0) { throw "apksigner sign failed ($LASTEXITCODE)" }
& (Join-Path $bt "apksigner.bat") verify --verbose $OutputPath
if ($LASTEXITCODE -ne 0) { throw "apksigner verify failed ($LASTEXITCODE)" }

# The root app_process client uses only public SDK classes and the framework's
# IContentProvider binder interface, so it has no generated stubs to compile.
& (Join-Path $jdk "javac.exe") -encoding UTF-8 -source 8 -target 8 -Xlint:-options -classpath $androidJar -d $clientClasses @clientSources
if ($LASTEXITCODE -ne 0) { throw "client javac failed ($LASTEXITCODE)" }
$clientClassFiles = @(Get-ChildItem -LiteralPath $clientClasses -Recurse -Filter "*.class" | ForEach-Object FullName)
& (Join-Path $jdk "java.exe") -cp (Join-Path $bt "lib\d8.jar") com.android.tools.r8.D8 --release --lib $androidJar --min-api 26 --output $clientDex @clientClassFiles
if ($LASTEXITCODE -ne 0) { throw "client d8 failed ($LASTEXITCODE)" }
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $ClientDexOutputPath) | Out-Null
Copy-Item -LiteralPath (Join-Path $clientDex "classes.dex") -Destination $ClientDexOutputPath -Force
Get-FileHash -LiteralPath $OutputPath -Algorithm SHA256 | Format-List
Get-FileHash -LiteralPath $ClientDexOutputPath -Algorithm SHA256 | Format-List
Write-Host "APK: $OutputPath"
Write-Host "CLIENT_DEX: $ClientDexOutputPath"
