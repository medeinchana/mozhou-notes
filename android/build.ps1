param(
    [string]$Sdk = $env:ANDROID_HOME,
    [string]$Jdk = $env:JAVA_HOME
)
$ErrorActionPreference = 'Stop'
if (!$Sdk) { $Sdk = 'D:\Android\android-sdk' }
if (!$Jdk) { $Jdk = 'D:\Android\openjdk\jdk-17.0.8.101-hotspot' }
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
$d8 = Join-Path $tools 'lib/d8.jar'

Add-Type -AssemblyName System.IO.Compression.FileSystem
$sources = @(Get-ChildItem "$PSScriptRoot/src" -File -Recurse -Filter '*.java' | ForEach-Object FullName)
$obj = New-Item -ItemType Directory -Path "$build/obj-$([guid]::NewGuid().ToString('N').Substring(0,8))"
Push-Location $obj.FullName
try {
    Invoke-MozhouTool "$tools/aapt2.exe" compile --dir ../../../android/res -o res.zip
    Invoke-MozhouTool "$tools/aapt2.exe" link --manifest ../../../android/AndroidManifest.xml -I $androidJar --java gen -o base.apk res.zip
    Invoke-MozhouTool "$Jdk/bin/javac.exe" -encoding UTF-8 -source 8 -target 8 -bootclasspath "$androidJar;$tools/core-lambda-stubs.jar" -d classes gen/cn/mozhou/notes/R.java @sources
    Invoke-MozhouTool "$Jdk/bin/jar.exe" cf app.jar -C classes .
    Invoke-MozhouTool $java -cp $d8 com.android.tools.r8.D8 --release --min-api 26 --lib $androidJar --output . app.jar

    # Package the bundled WebView UI and DEX only.
    $unsigned = Join-Path $build 'unsigned.apk'
    Copy-Item -LiteralPath base.apk -Destination $unsigned -Force
    $archive = [IO.Compression.ZipFile]::Open($unsigned, 'Update')
    try {
        foreach ($dex in (Get-ChildItem -Filter 'classes*.dex' -File)) {
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $dex.FullName, $dex.Name) | Out-Null
        }
        $root = (Get-Item -LiteralPath "$build/web").FullName
        foreach ($file in (Get-ChildItem -LiteralPath $root -Recurse -File)) {
            $name = 'assets/web/' + $file.FullName.Substring($root.Length + 1).Replace('\', '/')
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, $name) | Out-Null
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
    $hash = Get-FileHash -LiteralPath $apk -Algorithm SHA256
    [IO.File]::WriteAllText("$apk.sha256", ($hash.Hash.ToLowerInvariant() + '  ' + [IO.Path]::GetFileName($apk) + [Environment]::NewLine), [Text.Encoding]::ASCII)
    $hash
} finally { Pop-Location }
