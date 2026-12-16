$ErrorActionPreference = "Stop"

function Write-Step {
    param(
        [Parameter(Mandatory)]
        [string]$Message
    )

    Write-Host ""
    Write-Host "========================================================" -ForegroundColor Cyan
    Write-Host $Message -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Cyan
}

function Test-LastExitCode {
    param(
        [Parameter(Mandatory)]
        [string]$Operation
    )

    if ($LASTEXITCODE -ne 0) {
        throw "$Operation failed with exit code $LASTEXITCODE"
    }
}

# Resolve the repository root from this script's location in docs/.
$RepositoryRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepositoryRoot

$Namespace = "radio-platform"
$Region = "eu-west-2"
$ExpectedContext = "arn:aws:eks:eu-west-2:548722508417:cluster/radio-platform"
$RepositoryName = "synthetic-generator"
$ImageTag = "v0.8.9"

# ------------------------------------------------------------
# Prerequisite Checks
# ------------------------------------------------------------

Write-Step "Check Deployment Prerequisites"

$CurrentContext = kubectl config current-context
Test-LastExitCode "Read current Kubernetes context"

if ($CurrentContext -ne $ExpectedContext) {
    throw "Wrong Kubernetes context '$CurrentContext'. Expected '$ExpectedContext'."
}

Write-Host "Kubernetes context: $CurrentContext" -ForegroundColor Green

$AwsAccount = aws sts get-caller-identity `
    --query Account `
    --output text
Test-LastExitCode "Check AWS identity"

if ($AwsAccount -ne "548722508417") {
    throw "Wrong AWS account '$AwsAccount'. Expected 548722508417."
}

$NamespaceResult = kubectl get namespace $Namespace -o name
Test-LastExitCode "Check namespace $Namespace"

$ServiceAccountJson = kubectl get serviceaccount synthetic-generator `
    -n $Namespace `
    -o json
Test-LastExitCode "Check worker ServiceAccount"

$ServiceAccount = $ServiceAccountJson | ConvertFrom-Json
$RoleArn = $ServiceAccount.metadata.annotations.'eks.amazonaws.com/role-arn'

if (-not $RoleArn) {
    throw "ServiceAccount synthetic-generator is missing its IRSA role annotation."
}

Write-Host "Worker ServiceAccount IRSA role: $RoleArn" -ForegroundColor Green

foreach ($Verb in @("get", "create", "update")) {
    $Permission = kubectl auth can-i $Verb leases.coordination.k8s.io `
        --as=system:serviceaccount:${Namespace}:synthetic-generator `
        -n $Namespace
    Test-LastExitCode "Check worker Lease permission: $Verb"

    if ($Permission.Trim() -ne "yes") {
        throw "Worker ServiceAccount cannot $Verb Leases in namespace $Namespace."
    }
}

Write-Host "Worker ServiceAccount Lease permissions verified." -ForegroundColor Green

$ImageStatus = aws ecr describe-images `
    --repository-name $RepositoryName `
    --image-ids "imageTag=$ImageTag" `
    --region $Region `
    --query "imageDetails[0].imageStatus" `
    --output text
Test-LastExitCode "Check ECR image $RepositoryName`:$ImageTag"

if ($ImageStatus -ne "ACTIVE") {
    throw "ECR image $RepositoryName`:$ImageTag is not ACTIVE."
}

Write-Host "ECR image is available: $RepositoryName`:$ImageTag" -ForegroundColor Green

$StationDirectory = Join-Path $RepositoryRoot "kubernetes\stations"
$StationFiles = Get-ChildItem -Path $StationDirectory -File |
    Where-Object { $_.Extension -in @(".yaml", ".yml") }

if (-not $StationFiles) {
    throw "No Station YAML files found in $StationDirectory"
}

Write-Host "Station manifests to apply:" -ForegroundColor Yellow
$StationFiles | ForEach-Object { Write-Host "  $($_.Name)" }

# ------------------------------------------------------------
# Station Custom Resource Definition
# ------------------------------------------------------------

Write-Step "Deploy Station CRD"

kubectl apply -f kubernetes/station-crd.yaml
Test-LastExitCode "Apply Station CRD"

kubectl wait `
    --for=condition=Established `
    crd/stations.radio.example.com `
    --timeout=60s
Test-LastExitCode "Wait for Station CRD"

# ------------------------------------------------------------
# Station Controller Permissions and Deployment
# ------------------------------------------------------------

Write-Step "Deploy Station Controller RBAC"

kubectl apply -f kubernetes/station-controller-rbac.yaml
Test-LastExitCode "Apply Station controller RBAC"

Write-Step "Deploy Station Controller"

kubectl apply -f kubernetes/station-controller.yaml
Test-LastExitCode "Apply Station controller Deployment"

kubectl rollout status `
    deployment/station-controller `
    -n $Namespace `
    --timeout=180s
Test-LastExitCode "Wait for Station controller rollout"

# ------------------------------------------------------------
# Station Desired State
# ------------------------------------------------------------

Write-Step "Apply Station Resources"

kubectl apply -f $StationDirectory
Test-LastExitCode "Apply Station resources"

# Wait for every enabled Station in the directory to report ready.
$StationsJson = kubectl get stations -n $Namespace -o json
Test-LastExitCode "List Station resources"

$Stations = ($StationsJson | ConvertFrom-Json).items

foreach ($Station in $Stations) {
    $StationName = $Station.metadata.name
    $StationId = $Station.spec.id
    $WorkerDeployment = "$StationId-worker"

    Write-Step "Wait for $StationName"

    $Deadline = (Get-Date).AddMinutes(5)
    $Ready = $false
    $StatusMessage = ""

    while ((Get-Date) -lt $Deadline) {
        $StationJson = kubectl get station $StationName `
            -n $Namespace `
            -o json
        Test-LastExitCode "Read status for $StationName"

        $CurrentStation = $StationJson | ConvertFrom-Json
        $Ready = $CurrentStation.status.ready -eq $true
        $StatusMessage = $CurrentStation.status.message

        if ($Ready) {
            break
        }

        Start-Sleep -Seconds 5
    }

    if (-not $Ready) {
        throw "Station $StationName did not become ready within 5 minutes. Status: $StatusMessage"
    }

    kubectl rollout status `
        deployment/$WorkerDeployment `
        -n $Namespace `
        --timeout=300s
    Test-LastExitCode "Wait for $WorkerDeployment rollout"

    Write-Host "$StationName is ready: $StatusMessage" -ForegroundColor Green
}

# ------------------------------------------------------------
# Final Verification
# ------------------------------------------------------------

Write-Step "Verify Dynamic Station Controller"

kubectl get stations -n $Namespace
Test-LastExitCode "List Stations"

kubectl get deployments -n $Namespace
Test-LastExitCode "List Deployments"

kubectl get pods -n $Namespace -l app=station-controller
Test-LastExitCode "List Station controller pods"

kubectl get pods -n $Namespace -l app=station-worker
Test-LastExitCode "List Station worker pods"

Write-Host ""
Write-Host "Recent Station controller logs:" -ForegroundColor Yellow
kubectl logs deployment/station-controller `
    -n $Namespace `
    --tail=50
Test-LastExitCode "Read Station controller logs"

Write-Host ""
Write-Host "Dynamic Station controller setup complete." -ForegroundColor Green