$ErrorActionPreference = "Stop"

function Write-Step {
    param([string]$Message)

    Write-Host ""
    Write-Host "========================================================" -ForegroundColor Cyan
    Write-Host $Message -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Cyan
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
    548722508417.dkr.ecr.eu-west-2.amazonaws.com/synthetic-generator:v0.7.0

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
    pvc/synthetic-generator-spool `
    -n radio-platform `
    --timeout=120s

#------------------------------------------------------------
# Application Deployment
#------------------------------------------------------------

Write-Step "Deploy Application"

kubectl apply -f kubernetes/deployment.yaml

kubectl rollout status `
    deployment/synthetic-generator `
    -n radio-platform `
    --timeout=300s

kubectl get pods `
    -n radio-platform `
    -o wide

Write-Step "Deploy Service"

kubectl apply -f kubernetes/service.yaml

kubectl get svc `
    -n radio-platform `
    --show-labels

#------------------------------------------------------------
# Logs
#------------------------------------------------------------

Write-Step "Recent Application Logs"

kubectl logs `
    deployment/synthetic-generator `
    -n radio-platform `
    --tail=25

#------------------------------------------------------------
# PVC Verification
#------------------------------------------------------------

Write-Step "Verify Spool Mount"

$PodName = kubectl get pod `
    -n radio-platform `
    -l app=synthetic-generator `
    -o jsonpath="{.items[0].metadata.name}"

kubectl exec `
    -n radio-platform `
    $PodName `
    -- df -h

kubectl exec `
    -n radio-platform `
    $PodName `
    -- ls -la /spool

#------------------------------------------------------------
# Verify Uploads
#------------------------------------------------------------

Write-Step "Verify S3 Uploads"

aws s3 ls `
    s3://jsp-radio-recordings-bucket-2026-demo/ `
    --recursive `
    | Select-Object -First 20

#------------------------------------------------------------
# Monitoring Stack
#------------------------------------------------------------

Write-Step "Monitoring"

kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f -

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
# Health Checks
#------------------------------------------------------------

Write-Step "Platform Verification"

kubectl get pods -n radio-platform

kubectl get pvc -n radio-platform

kubectl get servicemonitors -A

kubectl get prometheusrules -A

Write-Host ""
Write-Host "Setup complete." -ForegroundColor Green