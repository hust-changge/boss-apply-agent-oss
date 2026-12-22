# Local OCR fallback for Windows PowerShell 5.1. Return UTF-8 JSON, one string per page.
param([Parameter(Mandatory = $true)][string]$PdfPath)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]

$taskFactory = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$actionFactory = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
} | Select-Object -First 1

function Wait-OcrOperation($Operation, [type]$ResultType) {
    $task = $taskFactory.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    return $task.GetAwaiter().GetResult()
}

function Get-OcrPageText($Page, $Engine) {
    $stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
    $bitmap = $null
    try {
        $options = [Windows.Data.Pdf.PdfPageRenderOptions]::new()
        # Render normal A4 text at about 250 dpi while bounding unusually large pages.
        $longSide = [Math]::Max([double]$Page.Size.Width, [double]$Page.Size.Height)
        $limit = [Math]::Min(3200, [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension)
        $scale = [Math]::Min(3.0, $limit / $longSide)
        $options.DestinationWidth = [uint32]($Page.Size.Width * $scale)
        $options.DestinationHeight = [uint32]($Page.Size.Height * $scale)
        $action = $Page.RenderToStreamAsync($stream, $options)
        [void]$actionFactory.Invoke($null, @($action)).GetAwaiter().GetResult()
        $stream.Seek(0)
        $decoder = Wait-OcrOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Wait-OcrOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Wait-OcrOperation ($Engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = foreach ($line in $result.Lines) {
            $line.Text.Trim() -replace '(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])', ''
        }
        return ($lines -join [Environment]::NewLine)
    }
    finally {
        if ($null -ne $bitmap) { $bitmap.Dispose() }
        $stream.Dispose()
        $Page.Dispose()
    }
}

try {
    $language = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages |
        Where-Object { $_.LanguageTag -match '^zh-(Hans|CN)' } | Select-Object -First 1
    $engine = if ($language) {
        [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
    } else {
        [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    }
    if (-not $engine) { throw 'No OCR language pack' }
    $path = (Resolve-Path -LiteralPath $PdfPath).ProviderPath
    $file = Wait-OcrOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
    $pdf = Wait-OcrOperation ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
    $pages = @(for ($i = 0; $i -lt [Math]::Min(40, [int]$pdf.PageCount); $i++) {
        Get-OcrPageText ($pdf.GetPage($i)) $engine
    })
    [Console]::WriteLine((ConvertTo-Json -InputObject $pages -Compress))
}
catch {
    [Console]::Error.WriteLine("Local OCR failed at line $($_.InvocationInfo.ScriptLineNumber) ($($_.Exception.GetType().Name)).")
    exit 1
}
