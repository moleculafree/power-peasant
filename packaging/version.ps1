# Shared version resolver for build.ps1 and deploy-exe.ps1.
# The version baseline is the highest of:
#   - local git tags vX.Y.Z;
#   - existing dist\release\PowerPeasant-vX.Y.Z-win64*.exe artifacts;
#   - dist\PowerPeasant\assets\version.json from the last local build.
# This lets -NoPublish builds advance the next version even when no new tag exists.

$script:ProjectRoot = Split-Path -Parent $PSScriptRoot

function Sync-ProjectTags {
    try {
        & git -C $script:ProjectRoot fetch --tags --quiet 2>$null | Out-Null
    } catch {
        # offline is fine; local tags and artifacts are still used
    }
}

function Get-ProjectVersionCandidates {
    $found = @{}

    try {
        $tags = @(& git -C $script:ProjectRoot tag --list 2>$null)
    } catch {
        $tags = @()
    }
    foreach ($tag in $tags) {
        if ($tag -match '^v?(\d+\.\d+\.\d+)$') {
            $value = $Matches[1]
            if (-not $found.ContainsKey($value)) {
                $found[$value] = [pscustomobject]@{
                    Version = $value
                    Source  = "tag $tag"
                }
            }
        }
    }

    $release = Join-Path $script:ProjectRoot 'dist\release'
    if (Test-Path $release) {
        Get-ChildItem -Path $release -Filter 'PowerPeasant-v*-win64*.exe' -File -ErrorAction SilentlyContinue |
            ForEach-Object {
                if ($_.Name -match '^PowerPeasant-v(\d+\.\d+\.\d+)-win64') {
                    $value = $Matches[1]
                    if (-not $found.ContainsKey($value)) {
                        $found[$value] = [pscustomobject]@{
                            Version = $value
                            Source  = "artifact $($_.Name)"
                        }
                    }
                }
            }
    }

    $built = Join-Path $script:ProjectRoot 'dist\PowerPeasant\assets\version.json'
    if (Test-Path $built) {
        try {
            $data = Get-Content $built -Raw | ConvertFrom-Json
            $buildName = [string]$data.build
            if ($buildName -notlike 'dev*' -and $data.version -match '^\d+\.\d+\.\d+$') {
                $value = $Matches[1]
                if (-not $found.ContainsKey($value)) {
                    $found[$value] = [pscustomobject]@{
                        Version = $value
                        Source  = 'last local build'
                    }
                }
            }
        } catch {
            # a broken version.json must not block the build
        }
    }

    @($found.Values | Sort-Object { [version]$_.Version } -Descending)
}

function Get-HighestProjectVersion {
    param([switch]$FetchTags)
    if ($FetchTags) { Sync-ProjectTags }
    $list = @(Get-ProjectVersionCandidates)
    if ($list.Count -eq 0) { return $null }
    return $list[0]
}

function Get-ProjectVersion {
    param(
        [string]$Version = '',
        [string]$Bump = '',
        [switch]$AllowDev,
        [switch]$FetchTags
    )

    if ($Bump -and $Bump -notin @('patch', 'minor', 'major')) {
        throw "Bump must be patch, minor or major (got '$Bump')."
    }

    if ($Version) {
        $text = $Version.Trim()
        if ($text -match '^v?(\d+)\.(\d+)\.(\d+)$') {
            $numeric = "$($Matches[1]).$($Matches[2]).$($Matches[3])"
            return [pscustomobject]@{
                Display = "v$numeric"
                Numeric = $numeric
                Source  = 'explicit version'
            }
        }
        if ($AllowDev -and $text -match '^dev-(\d+)$') {
            $numeric = "0.0.$($Matches[1])"
            return [pscustomobject]@{
                Display = $text
                Numeric = $numeric
                Source  = 'explicit dev build'
            }
        }
        throw "Version must look like v1.2.3 (got '$Version')."
    }

    $highest = Get-HighestProjectVersion -FetchTags:$FetchTags
    if (-not $highest) {
        if ($AllowDev) {
            return [pscustomobject]@{
                Display = 'dev'
                Numeric = '0.0.0'
                Source  = 'no tags or artifacts'
            }
        }
        return [pscustomobject]@{
            Display = 'v0.1.0'
            Numeric = '0.1.0'
            Source  = 'initial version'
        }
    }

    if (-not $Bump) {
        return [pscustomobject]@{
            Display = "v$($highest.Version)"
            Numeric = $highest.Version
            Source  = $highest.Source
        }
    }

    $parts = $highest.Version.Split('.')
    $major = [int]$parts[0]
    $minor = [int]$parts[1]
    $patch = [int]$parts[2]
    switch ($Bump) {
        'major' { $major++; $minor = 0; $patch = 0 }
        'minor' { $minor++; $patch = 0 }
        default { $patch++ }
    }
    $numeric = "$major.$minor.$patch"
    return [pscustomobject]@{
        Display = "v$numeric"
        Numeric = $numeric
        Source  = "bump from $($highest.Source)"
    }
}
