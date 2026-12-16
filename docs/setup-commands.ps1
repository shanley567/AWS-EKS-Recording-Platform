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
$TerraformDirectory = Join-Path $RepositoryRoot "terraform"
$StationDirectory = Join-Path $RepositoryRoot "kubernetes\stations"

$Region = "eu-west-2"
$ClusterName = "radio-platform"
$Namespace = "radio-platform"
$ExpectedAccount = "548722508417"
$RepositoryName = "synthetic-generator"
$StaticWorkerImageTag = "v0.8.2"
$ControllerImageTag = "v0.8.9"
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
# Verify Container Images
# ------------------------------------------------------------

Write-Step "Verify ECR Images"

foreach ($ImageTag in @($StaticWorkerImageTag, $ControllerImageTag)) {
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

    Write-Host "Verified ECR image: $RepositoryName`:$ImageTag" -ForegroundColor Green
}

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

$ServiceAccountJson = kubectl get serviceaccount synthetic-generator `
    -n $Namespace `
    -o json
Test-LastExitCode "Read worker ServiceAccount"

$ServiceAccount = $ServiceAccountJson | ConvertFrom-Json
$RoleArn = $ServiceAccount.metadata.annotations.'eks.amazonaws.com/role-arn'

if (-not $RoleArn) {
    throw "ServiceAccount synthetic-generator is missing its IRSA role annotation."
}

Write-Host "Worker IRSA role: $RoleArn" -ForegroundColor Green

Write-Step "Deploy Worker Lease RBAC"

kubectl apply -f kubernetes/lease-rbac.yaml
Test-LastExitCode "Apply worker Lease RBAC"

foreach ($Verb in @("get", "create", "update")) {
    $Permission = kubectl auth can-i $Verb leases.coordination.k8s.io `
        --as=system:serviceaccount:${Namespace}:synthetic-generator `
        -n $Namespace
    Test-LastExitCode "Check worker Lease permission: $Verb"

    if ($Permission.Trim() -ne "yes") {
        throw "Worker ServiceAccount cannot $Verb Leases in namespace $Namespace."
    }
}

Write-Host "Worker Lease permissions verified." -ForegroundColor Green

# ------------------------------------------------------------
# Station Configuration and Storage
# ------------------------------------------------------------

Write-Step "Deploy Static Station Configuration"

kubectl apply -f kubernetes/stations-configmap.yaml
Test-LastExitCode "Apply static station ConfigMap"

kubectl get configmap station-config -n $Namespace
Test-LastExitCode "Verify static station ConfigMap"

Write-Step "Deploy Storage Claim"

kubectl apply -f kubernetes/persistent-volume-claim.yaml
Test-LastExitCode "Apply generator storage claim"

kubectl get pvc -n $Namespace
Test-LastExitCode "List storage claims"

Write-Host "The current worker manifests do not mount generator-storage; worker output remains container-local." -ForegroundColor Yellow

# ------------------------------------------------------------
# Static Workers: Stations 001-004
# ------------------------------------------------------------

Write-Step "Deploy Static Station Workers"

kubectl apply -f kubernetes/station-worker.yaml
Test-LastExitCode "Apply static station workers"

$StaticDeployments = @(
    "station-001-worker",
    "station-002-worker",
    "station-003-worker",
    "station-004-worker"
)

foreach ($Deployment in $StaticDeployments) {
    kubectl rollout status `
        deployment/$Deployment `
        -n $Namespace `
        --timeout=300s
    Test-LastExitCode "Wait for $Deployment rollout"
}

# ------------------------------------------------------------
# Service
# ------------------------------------------------------------

Write-Step "Deploy Worker Service"

kubectl apply -f kubernetes/service.yaml
Test-LastExitCode "Apply synthetic-generator Service"

kubectl get service synthetic-generator -n $Namespace
Test-LastExitCode "Verify synthetic-generator Service"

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

    $Deadline = (Get-Date).AddMinutes(5)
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
        --timeout=300s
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

Write-Host ""
Write-Host "Recent station-001 S3 objects:" -ForegroundColor Yellow
aws s3api list-objects-v2 `
    --bucket $BucketName `
    --prefix "station-001/" `
    --query "sort_by(Contents,&LastModified)[-10:].{Key:Key,LastModified:LastModified,Size:Size}" `
    --output table
Test-LastExitCode "List recent S3 objects"

Write-Host ""
Write-Host "Full platform provisioning and dynamic Station deployment complete." -ForegroundColor Green