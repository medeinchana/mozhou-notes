param(
    [string]$Sdk = $env:ANDROID_HOME,
    [string]$Jdk = $env:JAVA_HOME
)
$ErrorActionPreference = 'Stop'
if (!$Sdk) { throw 'Set ANDROID_HOME or pass -Sdk.' }
if (!$Jdk) { throw 'Set JAVA_HOME or pass -Jdk.' }
$tools = Join-Path $Sdk 'build-tools/34.0.0'
$androidJar = Join-Path $Sdk 'platforms/android-34/android.jar'
$java = Join-Path $Jdk 'bin/java.exe'
$signer = Join-Path $tools 'lib/apksigner.jar'
$output = Join-Path (Split-Path $PSScriptRoot) 'output'
$build = Join-Path $output 'android-build'
$apk = Join-Path $output 'Mozhou-Android.apk'
$signing = Join-Path $PSScriptRoot '.signing'
$key = Join-Path $signing 'mozhou.p12'
$pass = Join-Path $signing 'password.txt'

function Invoke-MozhouTool($program) {
    & $program @args
    if ($LASTEXITCODE -ne 0) { throw "Build failed: $program ($LASTEXITCODE)" }
}

if (!(Test-Path -LiteralPath "$build/web/index.html")) { throw 'Build the mobile web bundle first.' }
if (!(Test-Path -LiteralPath $key) -and (Test-Path -LiteralPath $apk)) {
    throw 'Restore the existing android/.signing directory before building an update.'
}
& "$PSScriptRoot/prepare-speech.ps1"
# The D8 shipped with Build Tools 34 cannot read JNA's unnamed method parameters.
$d8 = Join-Path $build 'r8-8.7.18.jar'
if (!(Test-Path -LiteralPath $d8)) {
    Invoke-MozhouTool curl.exe -fsSL --retry 3 --connect-timeout 15 -o $d8 https://dl.google.com/dl/android/maven2/com/android/tools/r8/8.7.18/r8-8.7.18.jar
}
if ((Get-FileHash -LiteralPath $d8 -Algorithm SHA256).Hash -ne '58366F77067207C39A17D469DE7B05701D2877212A9C55201BCB0AF43E59E903') {
    throw 'D8 checksum mismatch.'
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$jars = @(Get-ChildItem "$build/speech/jars/*.jar" -File | ForEach-Object FullName)
$sources = @(Get-ChildItem "$PSScriptRoot/src" -File -Recurse -Filter '*.java' | ForEach-Object FullName)
$obj = New-Item -ItemType Directory -Path "$build/obj-$([guid]::NewGuid().ToString('N').Substring(0,8))"
Push-Location $obj.FullName
try {
    Invoke-MozhouTool "$tools/aapt2.exe" compile --dir ../../../android/res -o res.zip
    Invoke-MozhouTool "$tools/aapt2.exe" link --manifest ../../../android/AndroidManifest.xml -I $androidJar --java gen -o base.apk res.zip
    Invoke-MozhouTool "$Jdk/bin/javac.exe" -encoding UTF-8 -source 8 -target 8 -bootclasspath "$androidJar;$tools/core-lambda-stubs.jar" -classpath ($jars -join ';') -d classes gen/cn/mozhou/notes/R.java @sources
    Invoke-MozhouTool "$Jdk/bin/jar.exe" cf app.jar -C classes .
    Invoke-MozhouTool $java -cp $d8 com.android.tools.r8.D8 --release --min-api 26 --lib $androidJar --output . app.jar @jars

    # Include only the WebView bundle, verified speech assets, native libraries and DEX.
    $unsigned = Join-Path $build 'unsigned.apk'
    Copy-Item -LiteralPath base.apk -Destination $unsigned -Force
    $archive = [IO.Compression.ZipFile]::Open($unsigned, 'Update')
    try {
        foreach ($dex in (Get-ChildItem -Filter 'classes*.dex' -File)) {
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $dex.FullName, $dex.Name) | Out-Null
        }
        $folders = @{ 'web' = 'assets/web'; 'speech/assets' = 'assets'; 'speech/lib' = 'lib' }
        foreach ($folder in $folders.Keys) {
            $root = (Get-Item -LiteralPath "$build/$folder").FullName
            foreach ($file in (Get-ChildItem -LiteralPath $root -Recurse -File)) {
                $name = $folders[$folder] + '/' + $file.FullName.Substring($root.Length + 1).Replace('\', '/')
                [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, $name) | Out-Null
            }
        }
    } finally { $archive.Dispose() }
    Invoke-MozhouTool "$tools/zipalign.exe" -f 4 $unsigned ../aligned.apk

    # Keep this private key and password together for all future updates.
    if (!(Test-Path -LiteralPath $key)) {
        [IO.Directory]::CreateDirectory($signing) | Out-Null
        if (!(Test-Path -LiteralPath $pass)) {
            $bytes = New-Object byte[] 36
            $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
            try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
            [IO.File]::WriteAllText($pass, [Convert]::ToBase64String($bytes), [Text.Encoding]::ASCII)
        }
        Invoke-MozhouTool "$Jdk/bin/keytool.exe" -genkeypair -keystore $key -storetype PKCS12 '-storepass:file' $pass -alias mozhou -dname 'CN=Mozhou Android' -keyalg RSA -keysize 3072 -validity 10000
    }
    Invoke-MozhouTool $java -jar $signer sign --ks $key --ks-pass "file:$pass" --ks-key-alias mozhou --v4-signing-enabled false --out ../signed.apk ../aligned.apk
    Invoke-MozhouTool $java -jar $signer verify --verbose --print-certs ../signed.apk
    Invoke-MozhouTool "$tools/zipalign.exe" -c 4 ../signed.apk
    Invoke-MozhouTool "$tools/aapt.exe" dump badging ../signed.apk
    Copy-Item -LiteralPath ../signed.apk -Destination $apk -Force
    Get-FileHash -LiteralPath $apk -Algorithm SHA256
} finally { Pop-Location }
