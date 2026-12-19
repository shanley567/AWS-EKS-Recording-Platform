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

# This script is in docs/setup-scripts/.
$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$TerraformDirectory = Join-Path $RepositoryRoot "terraform"
$StationDirectory = Join-Path $RepositoryRoot "kubernetes\stations"

if (-not (Test-Path -LiteralPath $TerraformDirectory -PathType Container)) {
    throw "Terraform directory not found: $TerraformDirectory"
}

if (-not (Test-Path -LiteralPath $StationDirectory -PathType Container)) {
    throw "Station manifest directory not found: $StationDirectory"
}

$Region = "eu-west-2"
$ClusterName = "radio-platform"
$Namespace = "radio-platform"
$ExpectedAccount = "548722508417"
$RepositoryName = "synthetic-generator"
$ImageTag = "v0.9.0"
$BucketName = "jsp-radio-recordings-bucket-2026-demo"

# ------------------------------------------------------------
# Required Tool Checks
# ------------------------------------------------------------

Write-Step "Check Required Tools"

foreach ($Tool in @("terraform", "aws", "kubectl", "helm")) {
    if (-not (Get-Command $Tool -ErrorAction SilentlyContinue)) {
        throw "Required command '$Tool' was not found in PATH."
    }
}

# ------------------------------------------------------------
# Terraform Infrastructure
# ------------------------------------------------------------

Write-Step "Terraform Infrastructure"

Set-Location $TerraformDirectory

# terraform init
# Test-LastExitCode "terraform init"

# Write-Host "Review the Terraform plan before approving the apply." -ForegroundColor Yellow

# terraform plan
# Test-LastExitCode "terraform plan"

terraform apply
Test-LastExitCode "terraform apply"

# ------------------------------------------------------------
# AWS Identity and EKS Access
# ------------------------------------------------------------

Write-Step "Verify AWS Identity"

$AwsAccount = aws sts get-caller-identity `
    --query Account `
    --output text
Test-LastExitCode "Check AWS identity"

if ($AwsAccount -ne $ExpectedAccount) {
    throw "Authenticated to AWS account '$AwsAccount'; expected '$ExpectedAccount'."
}

Write-Host "AWS account verified: $AwsAccount" -ForegroundColor Green

Write-Step "Update EKS kubeconfig"

aws eks update-kubeconfig `
    --region $Region `
    --name $ClusterName
Test-LastExitCode "Update EKS kubeconfig"

kubectl get nodes -o wide
Test-LastExitCode "Connect to EKS and list nodes"

kubectl get pods -n kube-system
Test-LastExitCode "List kube-system pods"

# ------------------------------------------------------------
# Verify S3 Gateway Endpoint Routes
# ------------------------------------------------------------

Write-Step "Verify S3 Gateway Endpoint"

$VpcId = terraform output -raw vpc_id
Test-LastExitCode "Read Terraform VPC output"

$PrivateSubnetJson = terraform output -json private_subnet_ids
Test-LastExitCode "Read Terraform private subnet output"
$PrivateSubnetIds = $PrivateSubnetJson | ConvertFrom-Json

$EndpointId = aws ec2 describe-vpc-endpoints `
    --region $Region `
    --filters "Name=vpc-id,Values=$VpcId" `
              "Name=service-name,Values=com.amazonaws.$Region.s3" `
              "Name=vpc-endpoint-type,Values=Gateway" `
    --query "VpcEndpoints[?State=='available'].VpcEndpointId | [0]" `
    --output text
Test-LastExitCode "Find S3 Gateway Endpoint"

if (-not $EndpointId -or $EndpointId -eq "None") {
    throw "No available S3 Gateway Endpoint found for VPC $VpcId."
}

foreach ($SubnetId in $PrivateSubnetIds) {
    $RouteTableId = aws ec2 describe-route-tables `
        --region $Region `
        --filters "Name=association.subnet-id,Values=$SubnetId" `
        --query "RouteTables[0].RouteTableId" `
        --output text
    Test-LastExitCode "Find route table for subnet $SubnetId"

    if (-not $RouteTableId -or $RouteTableId -eq "None") {
        throw "No route table association found for private subnet $SubnetId."
    }

    $RouteState = aws ec2 describe-route-tables `
        --region $Region `
        --route-table-ids $RouteTableId `
        --query "RouteTables[0].Routes[?GatewayId=='$EndpointId'].State | [0]" `
        --output text
    Test-LastExitCode "Check S3 endpoint route for subnet $SubnetId"

    if ($RouteState -ne "active") {
        throw "S3 endpoint route is not active for subnet $SubnetId."
    }

    Write-Host "Verified S3 endpoint route: subnet=$SubnetId route-table=$RouteTableId" -ForegroundColor Green
}

# ------------------------------------------------------------
# ECR: Build, Login, and Push
# ------------------------------------------------------------

Write-Step "Build and Push Container"

# Ensure the Docker build context and relative paths are from the repository root.
Set-Location $RepositoryRoot

$RegistryUri = "${ExpectedAccount}.dkr.ecr.${Region}.amazonaws.com"
$RepositoryUri = "${RegistryUri}/${RepositoryName}"
$LocalImage = "${RepositoryName}:${ImageTag}"
$ImageUri = "${RepositoryUri}:${ImageTag}"

# Confirm that Terraform created the ECR repository.
$ExistingRepositoryUri = aws ecr describe-repositories `
    --repository-names $RepositoryName `
    --region $Region `
    --query "repositories[0].repositoryUri" `
    --output text
Test-LastExitCode "Verify ECR repository"

if ($ExistingRepositoryUri -ne $RepositoryUri) {
    throw "ECR repository URI mismatch. Expected '$RepositoryUri', received '$ExistingRepositoryUri'."
}

# Build from the application directory, tagging the image locally.
docker build `
    --tag $LocalImage `
    .\app
Test-LastExitCode "Build container image"

# Retrieve the ECR password, then send it through stdin to Docker.
$EcrPassword = aws ecr get-login-password --region $Region
Test-LastExitCode "Get ECR login password"

if ([string]::IsNullOrWhiteSpace($EcrPassword)) {
    throw "AWS returned an empty ECR login password."
}

try {
    $EcrPassword | docker login `
        --username AWS `
        --password-stdin `
        $RegistryUri
    Test-LastExitCode "Docker login"
}
finally {
    Remove-Variable EcrPassword -ErrorAction SilentlyContinue
}

# Tag and push the image to the explicit ECR registry and repository.
docker tag $LocalImage $ImageUri
Test-LastExitCode "Tag container image for ECR"

docker push $ImageUri
Test-LastExitCode "Push container image to ECR"

# Confirm that the pushed tag is available.
aws ecr describe-images `
    --repository-name $RepositoryName `
    --image-ids "imageTag=$ImageTag" `
    --region $Region `
    --query "imageDetails[0].{tag:imageTags[0],status:imageStatus,digest:imageDigest}" `
    --output table
Test-LastExitCode "Verify pushed ECR image"

# ------------------------------------------------------------
# Base Kubernetes Resources
# ------------------------------------------------------------

Set-Location $RepositoryRoot

Write-Step "Deploy Namespace"

kubectl apply -f kubernetes/namespace.yaml
Test-LastExitCode "Apply radio-platform namespace"

Write-Step "Deploy Worker ServiceAccount"

kubectl apply -f kubernetes/serviceaccount.yaml
Test-LastExitCode "Apply worker ServiceAccount"

$ServiceAccountJson = kubectl get serviceaccount $RepositoryName `
    -n $Namespace `
    -o json
Test-LastExitCode "Read worker ServiceAccount"

$ServiceAccount = $ServiceAccountJson | ConvertFrom-Json
$RoleArn = $ServiceAccount.metadata.annotations.'eks.amazonaws.com/role-arn'

if (-not $RoleArn) {
    throw "ServiceAccount $RepositoryName is missing its IRSA role annotation."
}

Write-Host "Worker IRSA role: $RoleArn" -ForegroundColor Green

Write-Step "Deploy Worker Lease RBAC"

kubectl apply -f kubernetes/lease-rbac.yaml
Test-LastExitCode "Apply worker Lease RBAC"

foreach ($Verb in @("get", "create", "update")) {
    $Permission = kubectl auth can-i $Verb leases.coordination.k8s.io `
        --as=system:serviceaccount:${Namespace}:$RepositoryName `
        -n $Namespace
    Test-LastExitCode "Check worker Lease permission: $Verb"

    if ($Permission.Trim() -ne "yes") {
        throw "Worker ServiceAccount cannot $Verb Leases in namespace $Namespace."
    }
}

Write-Host "Worker Lease permissions verified." -ForegroundColor Green

# ------------------------------------------------------------
# Service
# ------------------------------------------------------------

Write-Step "Deploy Worker Service"

kubectl apply -f kubernetes/service.yaml
Test-LastExitCode "Apply $RepositoryName Service"

kubectl get service synthetic-generator -n $Namespace
Test-LastExitCode "Verify synthetic-generator Service"

# ------------------------------------------------------------
# Deploy EFS Spool from Current Terraform Outputs
# ------------------------------------------------------------

Write-Step "Deploy EFS Spool"

Push-Location -LiteralPath $TerraformDirectory
try {
    $EfsFileSystemId = terraform output -raw spool_efs_file_system_id
    Test-LastExitCode "Read EFS file system ID from Terraform"

    $EfsAccessPointId = terraform output -raw spool_efs_access_point_id
    Test-LastExitCode "Read EFS access point ID from Terraform"
}
finally {
    Pop-Location
}

if ($EfsFileSystemId -notmatch '^fs-[0-9a-f]+$') {
    throw "Terraform returned an invalid EFS file system ID: '$EfsFileSystemId'"
}

if ($EfsAccessPointId -notmatch '^fsap-[0-9a-f]+$') {
    throw "Terraform returned an invalid EFS access point ID: '$EfsAccessPointId'"
}

$EfsManifestPath = Join-Path $RepositoryRoot "kubernetes\efs-spool.yaml"
$EfsManifest = Get-Content -Path $EfsManifestPath -Raw

$Placeholder = '__EFS_VOLUME_HANDLE__'
if (-not $EfsManifest.Contains($Placeholder)) {
    throw "Expected $Placeholder in $EfsManifestPath; refusing to apply a possibly stale EFS handle."
}

$EfsVolumeHandle = "${EfsFileSystemId}::${EfsAccessPointId}"
$RenderedEfsManifest = $EfsManifest.Replace($Placeholder, $EfsVolumeHandle)
$TemporaryEfsManifest = Join-Path `
    ([System.IO.Path]::GetTempPath()) `
    ("radio-platform-efs-spool-" + [guid]::NewGuid().ToString() + ".yaml")

try {
    Set-Content `
        -Path $TemporaryEfsManifest `
        -Value $RenderedEfsManifest `
        -Encoding UTF8

    kubectl apply -f $TemporaryEfsManifest
    Test-LastExitCode "Apply EFS spool PersistentVolume and PersistentVolumeClaim"
}
finally {
    if (Test-Path $TemporaryEfsManifest) {
        Remove-Item -Path $TemporaryEfsManifest -Force
    }
}

kubectl wait `
    --for=jsonpath='{.status.phase}'=Bound `
    pvc/radio-platform-spool `
    -n $Namespace `
    --timeout=180s
Test-LastExitCode "Wait for EFS spool PVC to bind"

kubectl get pv radio-platform-spool
Test-LastExitCode "Verify EFS spool PersistentVolume"

kubectl get pvc radio-platform-spool -n $Namespace
Test-LastExitCode "Verify EFS spool PersistentVolumeClaim"

# ------------------------------------------------------------
# Dynamic Station Controller
# ------------------------------------------------------------

Write-Step "Deploy Station CRD"

kubectl apply -f kubernetes/station-crd.yaml
Test-LastExitCode "Apply Station CRD"

kubectl wait `
    --for=condition=Established `
    crd/stations.radio.example.com `
    --timeout=60s
Test-LastExitCode "Wait for Station CRD"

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
# Dynamic Stations: Apply All YAML Files in kubernetes/stations
# ------------------------------------------------------------

Write-Step "Apply Dynamic Station Resources"

if (-not (Test-Path $StationDirectory)) {
    throw "Station manifest directory not found: $StationDirectory"
}

$StationFiles = Get-ChildItem -Path $StationDirectory -File |
    Where-Object { $_.Extension -in @(".yaml", ".yml") }

if (-not $StationFiles) {
    throw "No Station YAML files found in $StationDirectory."
}

Write-Host "Station manifests:" -ForegroundColor Yellow
$StationFiles | ForEach-Object { Write-Host "  $($_.Name)" }

kubectl apply -f $StationDirectory
Test-LastExitCode "Apply dynamic Station resources"

$StationsJson = kubectl get stations -n $Namespace -o json
Test-LastExitCode "List dynamic Station resources"

$Stations = ($StationsJson | ConvertFrom-Json).items

foreach ($Station in $Stations) {
    $StationName = $Station.metadata.name
    $StationId = $Station.spec.id
    $WorkerDeployment = "$StationId-worker"

    Write-Step "Wait for $StationName"

    $Deadline = (Get-Date).AddMinutes(1)
    $Ready = $false
    $StatusMessage = ""

    while ((Get-Date) -lt $Deadline) {
        $StationJson = kubectl get station $StationName `
            -n $Namespace `
            -o json
        Test-LastExitCode "Read $StationName status"

        $CurrentStation = $StationJson | ConvertFrom-Json
        $Ready = $CurrentStation.status.ready -eq $true
        $StatusMessage = $CurrentStation.status.message

        if ($Ready) {
            break
        }

        Start-Sleep -Seconds 5
    }

    if (-not $Ready) {
        throw "$StationName did not become ready within 5 minutes. Status: $StatusMessage"
    }

    kubectl rollout status `
        deployment/$WorkerDeployment `
        -n $Namespace `
        --timeout=100s
    Test-LastExitCode "Wait for $WorkerDeployment rollout"

    Write-Host "$StationName is ready: $StatusMessage" -ForegroundColor Green
}

# ------------------------------------------------------------
# Monitoring Stack and Observability
# ------------------------------------------------------------

Write-Step "Install Monitoring Stack"

kubectl create namespace monitoring `
    --dry-run=client `
    -o yaml |
    kubectl apply -f -
Test-LastExitCode "Create monitoring namespace"

helm repo add prometheus-community `
    https://prometheus-community.github.io/helm-charts
Test-LastExitCode "Add Prometheus Community Helm repository"

helm repo update
Test-LastExitCode "Update Helm repositories"

helm upgrade --install `
    monitoring `
    prometheus-community/kube-prometheus-stack `
    -n monitoring `
    --create-namespace `
    --wait `
    --timeout 10m
Test-LastExitCode "Install kube-prometheus-stack"

Write-Step "Deploy Observability Resources"

kubectl apply -f observability/servicemonitor.yaml
Test-LastExitCode "Apply ServiceMonitor"

kubectl apply -f observability/prometheus-rules.yaml
Test-LastExitCode "Apply Prometheus rules"

# ------------------------------------------------------------
# Final Verification
# ------------------------------------------------------------

Write-Step "Verify Platform"

kubectl get nodes -o wide
Test-LastExitCode "List EKS nodes"

kubectl get deployments -n $Namespace
Test-LastExitCode "List platform Deployments"

kubectl get pods -n $Namespace --show-labels
Test-LastExitCode "List platform pods"

kubectl get leases -n $Namespace
Test-LastExitCode "List station Leases"

kubectl get stations -n $Namespace
Test-LastExitCode "List dynamic Stations"

kubectl get servicemonitors -A
Test-LastExitCode "List ServiceMonitors"

kubectl get prometheusrules -A
Test-LastExitCode "List Prometheus rules"

Write-Host ""
Write-Host "Dynamic Station controller logs:" -ForegroundColor Yellow
kubectl logs deployment/station-controller `
    -n $Namespace `
    --tail=50
Test-LastExitCode "Read Station controller logs"

Write-Step "Recent S3 Objects for Active Stations"

$StationsJson = kubectl get stations `
    -n $Namespace `
    -o json
Test-LastExitCode "Get Station resources"

$StationResources = $StationsJson | ConvertFrom-Json
$ActiveStations = @(
    $StationResources.items |
        Where-Object {
            $_.spec.enabled -eq $true -and $_.status.ready -eq $true
        }
)

if ($ActiveStations.Count -eq 0) {
    Write-Host "No enabled, ready Stations found." -ForegroundColor Yellow
}
else {
    foreach ($Station in $ActiveStations) {
        $StationId = $Station.spec.id
        $Prefix = "$StationId/"

        Write-Host ""
        Write-Host "Last 4 S3 objects for ${StationId}:" -ForegroundColor Yellow

        $ObjectsJson = aws s3api list-objects-v2 `
            --bucket $BucketName `
            --prefix $Prefix `
            --output json
        Test-LastExitCode "List S3 objects for $StationId"

        $S3Response = $ObjectsJson | ConvertFrom-Json
        $RecentObjects = @(
            $S3Response.Contents |
                Sort-Object LastModified -Descending |
                Select-Object -First 4
        )

        if ($RecentObjects.Count -eq 0) {
            Write-Host "No objects found under s3://$BucketName/$Prefix" -ForegroundColor DarkYellow
        }
        else {
            $RecentObjects |
                Select-Object Key, LastModified, Size |
                Format-Table -AutoSize
        }
    }
}

Write-Host ""
Write-Host "Full platform provisioning and dynamic Station deployment complete." -ForegroundColor Green