# Radio Recording Platform - Startup Runbook

## Purpose

Rebuild and restore the complete platform after:

- Terraform destroy
- EKS cluster recreation
- Local development environment reset
- Application or container image replacement
- Monitoring stack reinstallation

This runbook restores:

- AWS infrastructure
- Amazon EKS
- Station worker deployments
- Kubernetes Station Leases
- Lease RBAC
- S3 upload pipeline
- Prometheus
- Grafana
- ServiceMonitor discovery
- Prometheus alert rules
- Health endpoints

---

# 1. Deploy AWS Infrastructure

From the Terraform directory:

```powershell
terraform init
terraform plan
terraform apply
```

Terraform also creates the S3 Gateway Endpoint and associates it with the VPC's private route tables. Verify it:

```powershell
aws ec2 describe-vpc-endpoints `
  --region eu-west-2 `
  --filters "Name=tag:Name,Values=radio-recordings-s3-gateway" `
  --query "VpcEndpoints[].[VpcEndpointId,State,RouteTableIds]" `
  --output table
```

Confirm the endpoint is `available` and has the private route tables associated.

Wait for:

```text
Apply complete!
```

Record the Terraform outputs:

- `cluster_name`
- `bucket_name`
- `ecr_repository_url`
- `generator_iam_role_arn`

Do not proceed if the wrong AWS account or cluster is active.

---

# 2. Configure kubectl

```powershell
aws eks update-kubeconfig `
  --region eu-west-2 `
  --name radio-platform
```

Verify connectivity:

```powershell
kubectl get nodes
kubectl get pods -n kube-system
```

Every node should have:

```text
STATUS   Ready
```

---

# 3. Verify Core Cluster Components

Expected components:

```text
aws-node
coredns
kube-proxy
ebs-csi-controller
ebs-csi-node
```

Check:

```powershell
kubectl get pods -n kube-system
kubectl get storageclass
```

The `gp2` storage class uses `kubernetes.io/aws-ebs` and `WaitForFirstConsumer`.

---

# 4. Verify ECR

```powershell
aws ecr describe-repositories `
  --repository-names synthetic-generator `
  --region eu-west-2
```

Expected repository:

```text
synthetic-generator
```

---

# 5. Build and Push the Application Image

From the repository root:

```powershell
Set-Location app
docker build -t synthetic-generator:v0.7.4 .
```

Authenticate:

```powershell
aws ecr get-login-password `
  --region eu-west-2 |
docker login `
  --username AWS `
  --password-stdin `
  548722508417.dkr.ecr.eu-west-2.amazonaws.com
```

Tag and push:

```powershell
docker tag synthetic-generator:v0.7.4 `
  548722508417.dkr.ecr.eu-west-2.amazonaws.com/synthetic-generator:v0.7.4

docker push `
  548722508417.dkr.ecr.eu-west-2.amazonaws.com/synthetic-generator:v0.7.4
```

Verify:

```powershell
aws ecr describe-images `
  --repository-name synthetic-generator `
  --region eu-west-2
```

---

# 6. Create Namespace

```powershell
kubectl apply -f kubernetes/namespace.yaml
kubectl get namespace radio-platform
```

---

# 7. Create Service Account

```powershell
kubectl apply -f kubernetes/serviceaccount.yaml
```

Verify:

```powershell
kubectl get sa synthetic-generator -n radio-platform
kubectl get sa synthetic-generator -n radio-platform -o yaml |
  Select-String "role-arn" -Context 0,2
```

Expected annotation:

```text
eks.amazonaws.com/role-arn
```

---

# 8. Deploy Station Lease RBAC

Apply:

```powershell
kubectl apply -f kubernetes/lease-rbac.yaml
```

Verify:

```powershell
kubectl get role,rolebinding -n radio-platform
```

Verify ServiceAccount permissions:

```powershell
kubectl auth can-i get leases.coordination.k8s.io `
  --as=system:serviceaccount:radio-platform:synthetic-generator `
  -n radio-platform

kubectl auth can-i create leases.coordination.k8s.io `
  --as=system:serviceaccount:radio-platform:synthetic-generator `
  -n radio-platform

kubectl auth can-i update leases.coordination.k8s.io `
  --as=system:serviceaccount:radio-platform:synthetic-generator `
  -n radio-platform
```

Expected:

```text
yes
yes
yes
```

---

# Dynamic Station Controller (Phase 14)

The controller manages Station custom resources by creating a per-station
ConfigMap and worker Deployment. The worker ServiceAccount and Lease RBAC must
already exist. This synthetic-only workflow does not require `stream_url`.

Apply the CRD and wait until Kubernetes has registered it:

```powershell
kubectl apply -f kubernetes/station-crd.yaml
kubectl wait `
  --for=condition=Established `
  crd/stations.radio.example.com `
  --timeout=60s
```

```powershell
kubectl apply -f kubernetes/station-controller-rbac.yaml
kubectl apply -f kubernetes/station-controller.yaml
kubectl rollout status deployment/station-controller `
  -n radio-platform `
  --timeout=180s
```

```powershell
kubectl apply -f kubernetes/stations/
```

```powershell
kubectl get station station-006 -n radio-platform -o yaml
kubectl get configmap station-006-config -n radio-platform
kubectl rollout status deployment/station-006-worker `
  -n radio-platform `
  --timeout=300s
kubectl get pods -n radio-platform -l station-id=station-006
```

```powershell
$WorkerPod = kubectl get pod `
  -n radio-platform `
  -l station-id=station-006 `
  -o jsonpath="{.items[0].metadata.name}"

kubectl logs $WorkerPod -n radio-platform `
  -c station-worker `
  --since=15m |
  Select-String "Lease acquired|Recording upload successful|Manifest upload successful"
```



# 9. Deploy Station Configuration

```powershell
kubectl apply -f kubernetes/stations-configmap.yaml
kubectl get configmap station-config -n radio-platform
```

---

# 10. Deploy Station Workers

Apply:

```powershell
kubectl apply -f kubernetes/station-worker.yaml
```

Verify deployments:

```powershell
kubectl get deployments -n radio-platform
```

Expected:

```text
station-001-worker
station-002-worker
station-003-worker
station-004-worker
```

Verify rollouts:

```powershell
kubectl rollout status deployment/station-001-worker -n radio-platform --timeout=300s
kubectl rollout status deployment/station-002-worker -n radio-platform --timeout=300s
kubectl rollout status deployment/station-003-worker -n radio-platform --timeout=300s
kubectl rollout status deployment/station-004-worker -n radio-platform --timeout=300s
```

Verify pods:

```powershell
kubectl get pods -n radio-platform --show-labels
```

Expected labels:

```text
app=station-worker
station-id=station-001
station-id=station-002
station-id=station-003
station-id=station-004
```

---

# 11. Verify Station Leases

```powershell
kubectl get leases -n radio-platform
```

Expected:

```text
station-001
station-002
station-003
station-004
```

Display Lease details:

```powershell
kubectl get leases -n radio-platform `
  -o custom-columns="NAME:.metadata.name,HOLDER:.spec.holderIdentity,DURATION:.spec.leaseDurationSeconds,RENEWED:.spec.renewTime"
```

Describe one Lease:

```powershell
kubectl describe lease station-001 -n radio-platform
```

The holder identity should resemble:

```text
station-001-worker-<pod-name>
```

The renewal time should update approximately every 30 seconds.

---

# 12. Verify Worker Logs

```powershell
kubectl logs deployment/station-001-worker -n radio-platform --tail=50
kubectl logs deployment/station-002-worker -n radio-platform --tail=50
kubectl logs deployment/station-003-worker -n radio-platform --tail=50
kubectl logs deployment/station-004-worker -n radio-platform --tail=50
```

Healthy logs include:

```text
Lease acquired
Lease renewed
Recording generated
Upload successful
Spool upload successful
```

The liveness and readiness endpoints should return:

```text
/health/live  -> OK
/health/ready -> READY
```

---

# 13. Deploy and Verify the Metrics Service

Apply:

```powershell
kubectl apply -f kubernetes/service.yaml
```

Verify service:

```powershell
kubectl get svc synthetic-generator `
  -n radio-platform `
  --show-labels
```

Verify endpoints:

```powershell
kubectl get endpoints synthetic-generator -n radio-platform
kubectl get endpointslices -n radio-platform `
  -l kubernetes.io/service-name=synthetic-generator
```

Four pod endpoints on port `8000` should be visible.

---

# 14. Persistent Storage Status

Apply:

```powershell
kubectl apply -f kubernetes/persistent-volume-claim.yaml
kubectl get pvc -n radio-platform
```

Current behavior:

- The PVC may remain Pending.
- It uses `WaitForFirstConsumer`.
- It is not mounted by the current worker manifests.
- Worker spools use container-local `/app/output`.
- `/app/output` is currently ephemeral.

Verify the station-001 pod has no PVC mount:

```powershell
kubectl get pod -n radio-platform `
  -l station-id=station-001 `
  -o jsonpath="{.items[0].spec.volumes[*].persistentVolumeClaim.claimName}"
```

Inspect storage events:

```powershell
kubectl describe pvc generator-storage -n radio-platform
```

The Pending state is expected until a pod mounts the claim.

---

# 15. Verify IRSA Credentials

Get a station pod:

```powershell
$PodName = kubectl get pod `
  -n radio-platform `
  -l station-id=station-001 `
  -o jsonpath="{.items[0].metadata.name}"

kubectl exec -n radio-platform $PodName `
  -- env | Select-String "AWS"
```

Expected variables:

```text
AWS_ROLE_ARN
AWS_WEB_IDENTITY_TOKEN_FILE
AWS_REGION
AWS_DEFAULT_REGION
```

---

# 16. Verify S3 Uploads

```powershell
aws s3 ls `
  s3://jsp-radio-recordings-bucket-2026-demo/ `
  --recursive |
Select-Object -Last 20
```

Expected prefixes:

```text
station-001/
station-002/
station-003/
station-004/
```

---

# 17. Create Monitoring Namespace

```powershell
kubectl create namespace monitoring `
  --dry-run=client `
  -o yaml |
kubectl apply -f -
```

---

# 18. Install kube-prometheus-stack

```powershell
helm repo add prometheus-community `
  https://prometheus-community.github.io/helm-charts

helm repo update

helm upgrade --install `
  monitoring `
  prometheus-community/kube-prometheus-stack `
  -n monitoring
```

Wait:

```powershell
kubectl rollout status `
  deployment/monitoring-grafana `
  -n monitoring `
  --timeout=300s
```

Verify:

```powershell
kubectl get pods -n monitoring
```

---

# 19. Deploy ServiceMonitor

```powershell
kubectl apply -f observability/servicemonitor.yaml
```

Verify:

```powershell
kubectl get servicemonitor -n monitoring
kubectl get servicemonitor synthetic-generator `
  -n monitoring `
  --show-labels
```

The ServiceMonitor must use:

```yaml
labels:
  release: monitoring
```

The Kubernetes Service must select:

```yaml
selector:
  app: station-worker
```

---

# 20. Deploy Prometheus Alerts

```powershell
kubectl apply -f observability/prometheus-rules.yaml
```

Verify:

```powershell
kubectl get prometheusrule -n monitoring
kubectl get prometheusrule radio-platform-alerts `
  -n monitoring `
  --show-labels
```

---

# 21. Verify Prometheus

Port-forward:

```powershell
kubectl port-forward `
  -n monitoring `
  svc/monitoring-kube-prometheus-prometheus `
  9090:9090
```

Open:

```text
http://localhost:9090
```

Verify metrics:

```promql
recordings_generated_total
s3_upload_success_total
lease_acquisition_success_total
lease_acquisition_failure_total
lease_renewal_total
lease_owner
```

Check recent renewal activity:

```promql
increase(lease_renewal_total[5m])
```

Approximately 10 renewals per worker may appear over five minutes. Prometheus scrape timing can change the exact number.

Check recent acquisition failures:

```promql
increase(lease_acquisition_failure_total[5m])
```

A zero increase indicates that any older acquisition failures are not continuing.

---

# 22. Verify Lease Metrics and Ownership

Run:

```powershell
kubectl get leases -n radio-platform
kubectl get pods -n radio-platform --show-labels
```

Port-forward Prometheus and compare the Kubernetes holders with the pod and metric labels.

Example Lease holder:

```text
station-002-worker-<pod-name>
```

Example metric labels:

```text
pod=station-002-worker-<pod-name>
station=station-002
holder=station-002-worker-<pod-name>
```

---

# 23. Get Grafana Credentials

Retrieve the secret directly rather than displaying it in setup logs:

```powershell
$PasswordBase64 = kubectl get secret monitoring-grafana `
  -n monitoring `
  -o jsonpath="{.data.admin-password}"

[System.Text.Encoding]::UTF8.GetString(
  [System.Convert]::FromBase64String($PasswordBase64)
)
```

Username:

```text
admin
```

---

# 24. Access Grafana

```powershell
kubectl port-forward `
  -n monitoring `
  svc/monitoring-grafana `
  3000:80
```

Open:

```text
http://localhost:3000
```

Import the dashboard:

```text
observability/dashboards/radio-recording.platform.json
```

---

# 25. Station Failover Test

Delete station 003’s pod:

```powershell
kubectl delete pod `
  -l station-id=station-003 `
  -n radio-platform
```

Watch pods:

```powershell
kubectl get pods -n radio-platform -w
```

Watch Leases:

```powershell
kubectl get leases -n radio-platform -w
```

Describe station 003:

```powershell
kubectl describe lease station-003 -n radio-platform
```

Expected result:

```text
Pod deleted
        |
        v
Replacement pod scheduled
        |
        v
Replacement starts
        |
        v
Replacement acquires or renews the station-003 Lease
        |
        v
Recording and uploads resume
```

---

# 26. Health Probe Validation

Port-forward station 001:

```powershell
kubectl port-forward deployment/station-001-worker `
  8001:8000 `
  -n radio-platform
```

Test:

```powershell
curl.exe http://localhost:8001/health/live
curl.exe http://localhost:8001/health/ready
curl.exe http://localhost:8001/metrics
```

Expected:

```text
Live:    OK
Ready:   READY
Metrics: recordings_generated_total
```

---

# 27. Alert Validation

## RecordingGapDetected

Trigger a controlled station gap:

```powershell
kubectl set env deployment/station-004-worker `
  FAULT_INJECTION_STATION=station-004 `
  -n radio-platform
```

Wait for freshness metrics to become stale.

Remove the fault:

```powershell
kubectl set env deployment/station-004-worker `
  FAULT_INJECTION_STATION- `
  -n radio-platform
```

The alert should fire during the fault and resolve after uploads resume.

## GeneratorPodDown

Scale a station worker to zero:

```powershell
kubectl scale deployment/station-004-worker `
  --replicas=0 `
  -n radio-platform
```

Restore:

```powershell
kubectl scale deployment/station-004-worker `
  --replicas=1 `
  -n radio-platform
```

## UploadFailuresDetected

Temporarily alter or remove IRSA upload access. Application logs should show:

```text
S3 upload failed
AccessDenied
AssumeRoleWithWebIdentity
```

Restore IRSA and wait for successful retries.

---

# Lease Troubleshooting

## Cumulative Acquisition Failures

`lease_acquisition_failure_total` is cumulative.

Check current growth:

```promql
increase(lease_acquisition_failure_total[5m])
```

If it is no longer increasing and `lease_acquisition_success_total` is `1`, prior failures have recovered.

Check logs:

```powershell
kubectl logs deployment/station-001-worker `
  -n radio-platform `
  --since=10m |
Select-String "Lease acquisition|Lease acquired|Forbidden|forbidden"
```

Common startup causes include:

- Missing `lease-rbac.yaml`
- Incorrect namespace
- Incorrect ServiceAccount
- Missing `coordination.k8s.io` apiGroup
- Kubernetes API credentials unavailable
- Wrong Role verbs

## Renewal Metrics Increasing

A successful 30-second renewal should increase `lease_renewal_total`.

Check:

```promql
increase(lease_renewal_total[5m])
```

Check Lease failure logs:

```powershell
kubectl logs deployment/station-001-worker `
  -n radio-platform `
  --since=10m |
Select-String "Lease renewal failed|Lease ownership lost"
```

If renewals increase and no ownership-loss log exists, renewal is operating normally.

## Lease Not Acquired

Check RBAC:

```powershell
kubectl get role,rolebinding -n radio-platform
kubectl auth can-i create leases.coordination.k8s.io `
  --as=system:serviceaccount:radio-platform:synthetic-generator `
  -n radio-platform
```

Check worker environment:

```powershell
kubectl exec -n radio-platform $PodName `
  -- printenv STATION_ID LEASES_ENABLED POD_NAME
```

Check logs:

```powershell
kubectl logs deployment/station-001-worker `
  -n radio-platform `
  --tail=100
```

## Worker Ready but Lease Unclear

Check the Lease:

```powershell
kubectl get lease station-001 -n radio-platform -o yaml
```

Check the pod:

```powershell
kubectl get pod -n radio-platform `
  -l station-id=station-001 `
  -o yaml
```

Confirm:

```text
Lease holder = pod holder identity
Lease renewTime = recent
Readiness = True
```

## Service Has No Endpoints

Check pod labels:

```powershell
kubectl get pods -n radio-platform --show-labels
```

Check Service selector:

```powershell
kubectl get svc synthetic-generator `
  -n radio-platform `
  -o jsonpath="{.spec.selector}"
```

Expected:

```json
{"app":"station-worker"}
```

Check endpoints:

```powershell
kubectl get endpoints synthetic-generator -n radio-platform
kubectl get endpointslices -n radio-platform `
  -l kubernetes.io/service-name=synthetic-generator
```

## ServiceMonitor Not Scraping

Verify:

```powershell
kubectl get servicemonitor synthetic-generator `
  -n monitoring `
  --show-labels
```

The required label is:

```yaml
release: monitoring
```

Verify endpoints are populated before troubleshooting Prometheus:

```powershell
kubectl get endpointslices -n radio-platform `
  -l kubernetes.io/service-name=synthetic-generator
```

## PVC Stays Pending

This is expected while the claim has no consumer.

Check:

```powershell
kubectl get pvc generator-storage -n radio-platform
kubectl describe pvc generator-storage -n radio-platform
```

Events should resemble:

```text
WaitForFirstConsumer
waiting for first consumer to be created before binding
```

This claim is not currently mounted to the station workers.

---

# Platform Operational Checklist

## Infrastructure

```text
✅ Terraform applied
✅ VPC created
✅ EKS cluster running
✅ Worker nodes ready
✅ ECR repository available
✅ S3 bucket available
```

## Application

```text
✅ Namespace created
✅ Service account created
✅ IRSA role attached
✅ Lease RBAC created
✅ Four station workers deployed
✅ Station configuration loaded
✅ Lease holders created
✅ Lease renewals successful
✅ S3 uploads successful
✅ Worker readiness successful
```

## Observability

```text
✅ Prometheus running
✅ Grafana running
✅ ServiceMonitor created
✅ Four workers scraped
✅ Lease metrics visible
✅ PrometheusRules loaded
✅ Health checks passing
✅ Recording metrics visible
```

## Storage

```text
✅ S3 is the current durable upload destination
⚠️ generator-storage is not currently mounted
⚠️ /app/output is currently container-local
```

## Remaining Milestones

```text
⬜ Graceful Lease release
⬜ Fencing tokens
⬜ Persistent-volume-backed station spool
⬜ AlertManager notifications
⬜ Real radio stream ingestion
```

---

# Current Version

```text
v0.7.4
```

Implemented features:

- Kubernetes station worker deployments
- Kubernetes coordination Leases
- One Lease per station
- Lease acquisition
- Lease renewal
- Lease owner metrics
- Lease acquisition metrics
- Lease renewal metrics
- Station-specific recording
- IRSA authentication
- S3 upload pipeline
- Prometheus metrics
- Grafana dashboards
- Health endpoints
- Prometheus alerts
- Pod replacement testing
- Multi-node EKS operation
