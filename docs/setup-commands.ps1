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

# ------------------------------------------------------------
# Terraform
# ------------------------------------------------------------

Write-Step "Terraform"

Set-Location "C:\Users\js105\Documents\Coding_portfolio\radio-recording-platform\terraform"

Write-Host "Run terraform plan manually before continuing." -ForegroundColor Yellow
terraform apply
Test-LastExitCode "terraform apply"

Write-Step "Verify S3 Gateway Endpoint"

aws ec2 describe-vpc-endpoints `
    --region eu-west-2 `
    --filters "Name=tag:Name,Values=radio-recordings-s3-gateway" `
    --query "VpcEndpoints[].[VpcEndpointId,State,RouteTableIds]" `
    --output table
Test-LastExitCode "Verify S3 Gateway Endpoint"

# ------------------------------------------------------------
# AWS / EKS
# ------------------------------------------------------------

Write-Step "Updating kubeconfig"

aws eks update-kubeconfig `
    --region eu-west-2 `
    --name radio-platform
Test-LastExitCode "aws eks update-kubeconfig"

kubectl get nodes
Test-LastExitCode "kubectl get nodes"

kubectl get pods -n kube-system
Test-LastExitCode "kubectl get pods in kube-system"

# ------------------------------------------------------------
# ECR
# ------------------------------------------------------------

Write-Step "Verifying ECR"

aws ecr describe-repositories `
    --repository-names synthetic-generator `
    --region eu-west-2|
    Select-String '"repositories"' -Context 0,12

Write-Step "Docker Login"

aws ecr get-login-password `
    --region eu-west-2 |
docker login `
    --username AWS `
    --password-stdin `
    548722508417.dkr.ecr.eu-west-2.amazonaws.com
Test-LastExitCode "Docker login"

Write-Step "Push Container"

$ImageTag = "v0.8.9"
$RepositoryUri = "548722508417.dkr.ecr.eu-west-2.amazonaws.com/synthetic-generator"
$ImageUri = "$RepositoryUri`:$ImageTag"

docker push $ImageUri

aws ecr describe-images `
    --repository-name synthetic-generator |
    Select-String '"imageTags"' -Context 0,2


# ------------------------------------------------------------
# Kubernetes Application
# ------------------------------------------------------------

Set-Location "C:\Users\js105\Documents\Coding_portfolio\radio-recording-platform"

Write-Step "Deploy Namespace"

kubectl apply -f kubernetes/namespace.yaml
Test-LastExitCode "Deploy namespace"

kubectl get ns

Write-Step "Deploy Service Account"

kubectl apply -f kubernetes/serviceaccount.yaml
Test-LastExitCode "Deploy service account"

kubectl get sa synthetic-generator -n radio-platform

kubectl get sa synthetic-generator -n radio-platform -o yaml |
    Select-String "role-arn" -Context 0,1

# ------------------------------------------------------------
# Station Lease RBAC
# ------------------------------------------------------------

Write-Step "Deploy Station Lease RBAC"

kubectl apply -f kubernetes/lease-rbac.yaml
Test-LastExitCode "Deploy Lease RBAC"

kubectl get role,rolebinding -n radio-platform
Test-LastExitCode "Get Lease RBAC"

kubectl auth can-i create leases.coordination.k8s.io `
    --as=system:serviceaccount:radio-platform:synthetic-generator `
    -n radio-platform
Test-LastExitCode "Check create Lease permission"

kubectl auth can-i update leases.coordination.k8s.io `
    --as=system:serviceaccount:radio-platform:synthetic-generator `
    -n radio-platform
Test-LastExitCode "Check update Lease permission"

# ------------------------------------------------------------
# Station Configuration
# ------------------------------------------------------------

Write-Step "Deploy Station Configuration"

kubectl apply -f kubernetes/stations-configmap.yaml
Test-LastExitCode "Deploy station ConfigMap"

kubectl get configmap station-config -n radio-platform

# ------------------------------------------------------------
# Persistent Storage Status
# ------------------------------------------------------------

Write-Step "Persistent Storage Status"

kubectl apply -f kubernetes/persistent-volume-claim.yaml
Test-LastExitCode "Deploy persistent-volume claim"

kubectl get pvc -n radio-platform
kubectl describe pvc generator-storage -n radio-platform

Write-Host ""
Write-Host "The current station worker manifests do not mount generator-storage." -ForegroundColor Yellow
Write-Host "/app/output is currently container-local and ephemeral." -ForegroundColor Yellow
Write-Host "WaitForFirstConsumer is expected until a pod mounts this claim." -ForegroundColor Yellow

# ------------------------------------------------------------
# Station Worker Deployments
# ------------------------------------------------------------

Write-Step "Deploy Application"

kubectl apply -f kubernetes/station-worker.yaml
Test-LastExitCode "Deploy station workers"

$Deployments = @(
    "station-001-worker",
    "station-002-worker",
    "station-003-worker",
    "station-004-worker"
)

foreach ($Deployment in $Deployments) {
    kubectl rollout status `
        deployment/$Deployment `
        -n radio-platform `
        --timeout=300s
    Test-LastExitCode "Rollout $Deployment"
}

kubectl get deployments -n radio-platform
kubectl get pods -n radio-platform --show-labels

# ------------------------------------------------------------
# Verify Station Leases
# ------------------------------------------------------------

Write-Step "Verify Station Leases"

kubectl get leases -n radio-platform
Test-LastExitCode "Get station Leases"

kubectl get leases -n radio-platform `
    -o custom-columns="NAME:.metadata.name,HOLDER:.spec.holderIdentity,DURATION:.spec.leaseDurationSeconds,RENEWED:.spec.renewTime"

foreach ($Station in @("station-001", "station-002", "station-003", "station-004")) {
    kubectl describe lease $Station -n radio-platform |
        Select-String "HolderIdentity|LeaseDurationSeconds|RenewTime|AcquireTime"
}

# ------------------------------------------------------------
# Deploy Service
# ------------------------------------------------------------

Write-Step "Deploy Service"

kubectl apply -f kubernetes/service.yaml
Test-LastExitCode "Deploy synthetic-generator Service"

kubectl get svc synthetic-generator `
    -n radio-platform `
    --show-labels

kubectl get endpoints synthetic-generator -n radio-platform
kubectl get endpointslices -n radio-platform `
    -l kubernetes.io/service-name=synthetic-generator

# ------------------------------------------------------------
# Application Logs
# ------------------------------------------------------------

Write-Step "Recent Application Logs"

foreach ($Deployment in $Deployments) {
    Write-Host ""
    Write-Host "Logs: $Deployment" -ForegroundColor Yellow

    kubectl logs deployment/$Deployment `
        -n radio-platform `
        --tail=25
}

# ------------------------------------------------------------
# Station Configuration Verification
# ------------------------------------------------------------

Write-Step "Validate Station Worker Configuration"

$PodName = kubectl get pod `
    -n radio-platform `
    -l station-id=station-001 `
    -o jsonpath="{.items[0].metadata.name}"

if (-not $PodName) {
    throw "Could not find a station-001 worker pod"
}

Write-Host ""
Write-Host "Station 001 Pod: $PodName" -ForegroundColor Yellow

kubectl exec -n radio-platform $PodName `
    -- printenv STATION_ID LEASES_ENABLED POD_NAME STATIONS_CONFIG_PATH OUTPUT_DIR

kubectl exec -n radio-platform $PodName `
    -- sh -c "head -20 /app/stations.yaml"

$PersistentClaimName = kubectl get pod `
    -n radio-platform `
    -l station-id=station-001 `
    -o jsonpath="{.items[0].spec.volumes[*].persistentVolumeClaim.claimName}"

Write-Host ""
if ($PersistentClaimName) {
    Write-Host "Persistent claim mounted: $PersistentClaimName" -ForegroundColor Yellow
}
else {
    Write-Host "No persistent claim mounted by station-001." -ForegroundColor Yellow
    Write-Host "The current spool uses container-local /app/output." -ForegroundColor Yellow
}

# ------------------------------------------------------------
# Verify S3 Uploads
# ------------------------------------------------------------

Write-Step "Verify S3 Uploads"

Write-Host ""
aws s3 ls `
s3://jsp-radio-recordings-bucket-2026-demo/station-001/ `
--recursive |
Select-Object -Last 2
Test-LastExitCode "List S3 objects"
Write-Host ""
aws s3 ls `
s3://jsp-radio-recordings-bucket-2026-demo/station-001/ `
--recursive |
Select-Object -Last 2
Test-LastExitCode "List S3 objects"
Write-Host ""
aws s3 ls `
s3://jsp-radio-recordings-bucket-2026-demo/station-001/ `
--recursive |
Select-Object -Last 2
Test-LastExitCode "List S3 objects"
Write-Host ""
aws s3 ls `
s3://jsp-radio-recordings-bucket-2026-demo/station-001/ `
--recursive |
Select-Object -Last 2
Test-LastExitCode "List S3 objects"
Write-Host ""

# ------------------------------------------------------------
# Monitoring Stack
# ------------------------------------------------------------

Write-Step "Monitoring"

kubectl create namespace monitoring `
    --dry-run=client `
    -o yaml |
kubectl apply -f -
Test-LastExitCode "Create monitoring namespace"

helm repo add prometheus-community `
    https://prometheus-community.github.io/helm-charts
helm repo update
Test-LastExitCode "Update Helm repositories"

helm upgrade --install `
    monitoring `
    prometheus-community/kube-prometheus-stack `
    -n monitoring
Test-LastExitCode "Install kube-prometheus-stack"

Write-Step "Waiting For Prometheus Stack"

kubectl rollout status `
    deployment/monitoring-grafana `
    -n monitoring `
    --timeout=300s
Test-LastExitCode "Grafana rollout"

kubectl get pods -n monitoring

# ------------------------------------------------------------
# Observability
# ------------------------------------------------------------

Write-Step "Deploy Observability"

kubectl apply -f observability/servicemonitor.yaml
Test-LastExitCode "Deploy ServiceMonitor"

kubectl apply -f observability/prometheus-rules.yaml
Test-LastExitCode "Deploy PrometheusRules"

Write-Host ""

kubectl get servicemonitors -A
Write-Host ""

kubectl get prometheusrules -A
Write-Host ""

kubectl get prometheusrule `
    radio-platform-alerts `
    -n monitoring `
    --show-labels

# # ------------------------------------------------------------
# # Grafana Password
# # ------------------------------------------------------------

# Write-Step "Grafana Credentials"

# $GrafanaPassword = (
#     kubectl get secret monitoring-grafana `
#         -n monitoring `
#         -o jsonpath="{.data.admin-password}"
# )

# if ($GrafanaPassword) {
#     $GrafanaPassword = [System.Text.Encoding]::UTF8.GetString(
#         [System.Convert]::FromBase64String($GrafanaPassword)
#     )

#     Write-Host ""
#     Write-Host "Grafana password is available in the monitoring-grafana secret." -ForegroundColor Yellow
#     Write-Host "Username: admin" -ForegroundColor Green
# }
# else {
#     Write-Host "Could not read the Grafana admin password." -ForegroundColor Red
# }

# ------------------------------------------------------------
# Platform Verification
# ------------------------------------------------------------

Write-Step "Platform Verification"

kubectl get pods -n radio-platform
kubectl get deployments -n radio-platform
kubectl get leases -n radio-platform
kubectl get endpointslices -n radio-platform
kubectl get pvc -n radio-platform
kubectl get servicemonitors -A
kubectl get prometheusrules -A
kubectl get pods -n monitoring

Write-Host ""
Write-Host "Setup complete." -ForegroundColor Green