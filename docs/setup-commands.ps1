$ErrorActionPreference = "Stop"

function Write-Step {
    param([string]$Message)

    Write-Host ""
    Write-Host "========================================================" -ForegroundColor Cyan
    Write-Host $Message -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Cyan
}

function Write-Success {
    param([string]$Message)

    Write-Host ""
    Write-Host "[PASS] $Message" -ForegroundColor Green
}

function Write-Warning {
    param([string]$Message)

    Write-Host ""
    Write-Host "[WARN] $Message" -ForegroundColor Yellow
}

function Write-Failure {
    param([string]$Message)

    Write-Host ""
    Write-Host "[FAIL] $Message" -ForegroundColor Red
}

function Invoke-CommandCheck {

    param(
        [scriptblock]$Command,
        [string]$ErrorMessage
    )

    & $Command

    if ($LASTEXITCODE -ne 0) {

        Write-Failure $ErrorMessage

        throw $ErrorMessage
    }
}

#------------------------------------------------------------
# Terraform
#------------------------------------------------------------

Write-Step "Terraform"

Set-Location "C:\Users\js105\Documents\Coding_portfolio\radio-recording-platform\terraform"

Write-Host "Run terraform plan manually before continuing." -ForegroundColor Yellow

terraform apply

#------------------------------------------------------------
# AWS / EKS
#------------------------------------------------------------

Write-Step "Updating kubeconfig"

aws eks update-kubeconfig `
    --region eu-west-2 `
    --name radio-platform

kubectl get nodes

kubectl get pods -n kube-system

#------------------------------------------------------------
# ECR
#------------------------------------------------------------

Write-Step "Verifying ECR"

aws ecr describe-repositories `
    --repository-names synthetic-generator `
    --region eu-west-2 |
    Select-String '"repositories"' -Context 1,10

Write-Step "Docker Login"

aws ecr get-login-password `
    --region eu-west-2 |
docker login `
    --username AWS `
    --password-stdin `
    548722508417.dkr.ecr.eu-west-2.amazonaws.com

Write-Step "Push Container"

docker push `
    548722508417.dkr.ecr.eu-west-2.amazonaws.com/synthetic-generator:v0.7.2

if ($LASTEXITCODE -ne 0) {

    Write-Failure "Docker push failed"

    exit 1
}

Write-Success "Container pushed successfully"

aws ecr describe-images `
    --repository-name synthetic-generator |
    Select-String '"imageTags"' -Context 0,2

#------------------------------------------------------------
# Kubernetes Application
#------------------------------------------------------------

Set-Location "C:\Users\js105\Documents\Coding_portfolio\radio-recording-platform"

Write-Step "Deploy Namespace"

kubectl apply -f kubernetes/namespace.yaml

kubectl get ns

Write-Step "Deploy Service Account"

kubectl apply -f kubernetes/serviceaccount.yaml

kubectl get sa -n radio-platform

kubectl get sa `
    synthetic-generator `
    -n radio-platform `
    -o yaml |
    Select-String "role-arn" -Context 0,1

#------------------------------------------------------------
# Persistent Storage
#------------------------------------------------------------

Write-Step "Deploy Persistent Storage"

kubectl apply -f kubernetes/persistent-volume-claim.yaml

kubectl get pvc `
    -n radio-platform

kubectl wait `
    --for=condition=Bound `
    pvc/generator-storage `
    -n radio-platform `
    --timeout=60s

if ($LASTEXITCODE -ne 0) {

    Write-Failure "PVC failed to bind"

    kubectl get pvc `
        -n radio-platform

    exit 1
}

Write-Success "PVC successfully bound"

#------------------------------------------------------------
# Station Configuration
#------------------------------------------------------------

Write-Step "Deploy Station Configuration"

kubectl apply `
    -f kubernetes/stations-configmap.yaml

kubectl get configmap `
    station-config `
    -n radio-platform
#------------------------------------------------------------
# Application Deployment
#------------------------------------------------------------

Write-Step "Deploy Application"

kubectl apply -f kubernetes/deployment.yaml

kubectl rollout status `
    deployment/synthetic-generator `
    -n radio-platform `
    --timeout=45s

$PodStatus = kubectl get pod `
    -n radio-platform `
    -l app=synthetic-generator `
    -o jsonpath="{.items[0].status.phase}"

if ($PodStatus -ne "Running") {

    Write-Failure "Application deployment failed"

    kubectl get pods `
        -n radio-platform `
        -o wide

    kubectl describe deployment `
        synthetic-generator `
        -n radio-platform

    exit 1
}

$WaitingReason = kubectl get pod `
    -n radio-platform `
    -l app=synthetic-generator `
    -o jsonpath="{.items[0].status.containerStatuses[0].state.waiting.reason}"

if (
    $WaitingReason -eq "ImagePullBackOff" -or
    $WaitingReason -eq "ErrImagePull"
) {

    Write-Failure "Container image pull failed"

    kubectl describe pod `
        $(
            kubectl get pod `
                -n radio-platform `
                -l app=synthetic-generator `
                -o jsonpath="{.items[0].metadata.name}"
        ) `
        -n radio-platform

    exit 1
}


Write-Success "Application successfully deployed"

kubectl get pods `
    -n radio-platform `
    -o wide

Write-Step "Deploy Service"

kubectl apply -f kubernetes/service.yaml

kubectl get svc `
    -n radio-platform `
    --show-labels

#------------------------------------------------------------
# Application Logs
#------------------------------------------------------------

Write-Step "Recent Application Logs"

kubectl logs `
    deployment/synthetic-generator `
    -n radio-platform `
    --tail=25

#------------------------------------------------------------
# Persistent Storage Verification
#------------------------------------------------------------

Write-Step "Verify Persistent Storage"

$PodName = kubectl get pod `
    -n radio-platform `
    -l app=synthetic-generator `
    -o jsonpath="{.items[0].metadata.name}"

#------------------------------------------------------------
# Configuration Externalisation Verification
#------------------------------------------------------------

Write-Step "Validate Configuration Externalisation"

Write-Host ""
Write-Host "Station Configuration Environment Variable" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- printenv STATIONS_CONFIG_PATH

Write-Host ""
Write-Host "Mounted ConfigMap Contents" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- sh -c "head -20 /app/stations.yaml"

Write-Host ""
Write-Host "Current Pod" -ForegroundColor Yellow
Write-Host $PodName

Write-Host ""
Write-Host "Mounted Filesystems" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- df -h

Write-Host ""
Write-Host "Application Environment" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- sh -c "env | grep -E 'OUTPUT_DIR|STATIONS_CONFIG_PATH|GENERATION_INTERVAL_SECONDS|RETRY_BASE_DELAY_SECONDS|MAX_RETRY_DELAY_SECONDS|MAX_RETRY_ATTEMPTS|LOG_LEVEL|FAULT_INJECTION_STATION'"

Write-Host ""
Write-Host "Station Configuration" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- sh -c "env | grep STATIONS"

kubectl exec `
    -n radio-platform `
    $PodName `
    -- sh -c "head -20 /app/stations.yaml"

Write-Host ""
Write-Host "Persistent Volume Root" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- ls -la /data

Write-Host ""
Write-Host "Recording Storage Location" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- ls -la /data/output

Write-Host ""
Write-Host "Stored Recording Files (first 20)" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- sh -c "find /data/output -type f | head -20"

Write-Host ""
Write-Host "Creating PVC Persistence Test File" -ForegroundColor Yellow

kubectl exec `
    -n radio-platform `
    $PodName `
    -- touch /data/persistence-test.txt

kubectl exec `
    -n radio-platform `
    $PodName `
    -- ls -la /data

Write-Host ""
Write-Host "PVC persistence file created." -ForegroundColor Green
Write-Host "After a rollout restart, verify persistence-test.txt still exists." -ForegroundColor Yellow

#------------------------------------------------------------
# Verify Uploads
#------------------------------------------------------------

Write-Step "Verify S3 Uploads"

aws s3 ls `
    s3://jsp-radio-recordings-bucket-2026-demo/ `
    --recursive |
    Select-Object -Last 10

#------------------------------------------------------------
# Monitoring Stack
#------------------------------------------------------------

Write-Step "Monitoring"

kubectl create namespace monitoring `
    --dry-run=client `
    -o yaml |
    kubectl apply -f -

helm repo add `
    prometheus-community `
    https://prometheus-community.github.io/helm-charts

helm repo update

helm upgrade --install `
    monitoring `
    prometheus-community/kube-prometheus-stack `
    -n monitoring

Write-Step "Waiting For Prometheus Stack"

kubectl rollout status `
    deployment/monitoring-grafana `
    -n monitoring `
    --timeout=300s

kubectl get pods `
    -n monitoring

#------------------------------------------------------------
# Observability
#------------------------------------------------------------

Write-Step "Deploy Observability"

kubectl apply `
    -f observability/servicemonitor.yaml

kubectl apply `
    -f observability/prometheus-rules.yaml

kubectl get prometheusrules `
    -n monitoring

kubectl get prometheusrule `
    radio-platform-alerts `
    -n monitoring `
    --show-labels

#------------------------------------------------------------
# Grafana
#------------------------------------------------------------

Write-Step "Grafana Credentials"

$GrafanaPassword = [System.Text.Encoding]::UTF8.GetString(
    [System.Convert]::FromBase64String(
        (
            kubectl get secret `
                monitoring-grafana `
                -n monitoring `
                -o jsonpath="{.data.admin-password}"
        )
    )
)

Write-Host ""
Write-Host "Grafana Admin Password:" -ForegroundColor Yellow
Write-Host $GrafanaPassword -ForegroundColor Green

#------------------------------------------------------------
# Platform Verification
#------------------------------------------------------------

Write-Step "Platform Verification"

kubectl get pods -n radio-platform

kubectl get pvc -n radio-platform

kubectl get servicemonitors -A

kubectl get prometheusrules -A

Write-Host ""
Write-Host "Setup complete." -ForegroundColor Green