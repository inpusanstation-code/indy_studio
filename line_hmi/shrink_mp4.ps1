# 비전 녹화 용량 줄이기: 윈도우에 들어 있는 변환기로 H.264 MP4 다시 압축 (vision_rec.py 가 부름, 따로 설치할 것 없음)
param([string]$Src,[string]$Dst,[int]$Kbps=600)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Media.Transcoding.MediaTranscoder,Windows.Media.Transcoding,ContentType=WindowsRuntime]
[void][Windows.Media.MediaProperties.MediaEncodingProfile,Windows.Media.MediaProperties,ContentType=WindowsRuntime]
$m=[System.WindowsRuntimeSystemExtensions].GetMethods()|?{$_.Name -eq 'AsTask'}
$op=($m|?{$_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
$ap=($m|?{$_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncActionWithProgress`1'})[0]
function Wait-Op($o,$t){$k=$op.MakeGenericMethod($t).Invoke($null,@($o));$k.Wait();$k.Result}
$s=Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Src)) ([Windows.Storage.StorageFile])
$dir=Wait-Op ([Windows.Storage.StorageFolder]::GetFolderFromPathAsync((Split-Path $Dst))) ([Windows.Storage.StorageFolder])
$d=Wait-Op ($dir.CreateFileAsync((Split-Path $Dst -Leaf),[Windows.Storage.CreationCollisionOption]::ReplaceExisting)) ([Windows.Storage.StorageFile])
$in=Wait-Op ([Windows.Media.MediaProperties.MediaEncodingProfile]::CreateFromFileAsync($s)) ([Windows.Media.MediaProperties.MediaEncodingProfile])
$p=[Windows.Media.MediaProperties.MediaEncodingProfile]::CreateMp4([Windows.Media.MediaProperties.VideoEncodingQuality]::HD720p)
$p.Audio=$null
$p.Video.Width=$in.Video.Width; $p.Video.Height=$in.Video.Height
$p.Video.FrameRate.Numerator=$in.Video.FrameRate.Numerator; $p.Video.FrameRate.Denominator=$in.Video.FrameRate.Denominator
$p.Video.Bitrate=$Kbps*1000
$t=New-Object Windows.Media.Transcoding.MediaTranscoder
$r=Wait-Op ($t.PrepareFileTranscodeAsync($s,$d,$p)) ([Windows.Media.Transcoding.PrepareTranscodeResult])
if(-not $r.CanTranscode){ throw "CanTranscode: $($r.FailureReason)" }
$k=$ap.MakeGenericMethod([double]).Invoke($null,@($r.TranscodeAsync())); $k.Wait()
"ok"
