$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$speechRoot = Join-Path (Split-Path $PSScriptRoot) 'output/android-build/speech'
$downloads = Join-Path $speechRoot 'downloads'
$maven = 'https://repo.maven.apache.org/maven2'
[IO.Directory]::CreateDirectory($downloads) | Out-Null

function Get-SpeechArtifact($url, $sha256) {
    $path = Join-Path $downloads ([IO.Path]::GetFileName($url))
    $source = $path
    if (!(Test-Path -LiteralPath $path)) {
        $source = "$path.part"
        & curl.exe -fsSL --connect-timeout 15 --retry 3 --output $source $url
        if ($LASTEXITCODE -ne 0) { throw "Could not download $url" }
    }
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $sha256) {
        throw "SHA-256 check failed: $source"
    }
    if ($path -ne $source) { Move-Item -LiteralPath $source -Destination $path }
    return $path
}

$model = Get-SpeechArtifact 'https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip' '3AF8B0E7E0F835AE9D414CE5DF580237A3CFB08D586C9FBBB0F7FF29AD5B14BA'
$vosk = Get-SpeechArtifact "$maven/com/alphacephei/vosk-android/0.3.75/vosk-android-0.3.75.aar" 'AB2F8B91AC8051561AA325546B35FED9A68B36B8121BAC5C6FB927525C4ADFAD'
$jna = Get-SpeechArtifact "$maven/net/java/dev/jna/jna/5.18.1/jna-5.18.1.aar" '7F053E3EC99E14DD71259C82C1C8A02738D64A13C31226B2ACC170F3060951E0'
$license = Get-SpeechArtifact 'https://www.apache.org/licenses/LICENSE-2.0.txt' 'CFC7749B96F63BD31C3C42B5C471BF756814053E847C10F3EB003417BC523D30'

foreach ($file in @($model, $vosk, $jna)) {
    $archive = [IO.Compression.ZipFile]::OpenRead($file)
    try {
        foreach ($entry in $archive.Entries) {
            if (!$entry.Name) { continue }
            if ($file -eq $model) {
                $target = Join-Path $speechRoot "assets/$($entry.FullName)"
            } elseif ($entry.FullName -eq 'classes.jar') {
                $target = Join-Path $speechRoot "jars/$([IO.Path]::GetFileNameWithoutExtension($file)).jar"
            } elseif ($entry.FullName -match '^jni/((arm64-v8a|armeabi-v7a|x86|x86_64)/lib\w+\.so)$') {
                $target = Join-Path $speechRoot "lib/$($Matches[1])"
            } else {
                continue
            }
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
            if ((Test-Path -LiteralPath $target) -and (Get-Item -LiteralPath $target).Length -eq $entry.Length) { continue }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $false)
        }
    } finally {
        $archive.Dispose()
    }
}

$licenses = [IO.Directory]::CreateDirectory((Join-Path $speechRoot 'assets/licenses'))
Copy-Item -LiteralPath $license, (Join-Path $PSScriptRoot 'speech-notices.txt') -Destination $licenses.FullName
