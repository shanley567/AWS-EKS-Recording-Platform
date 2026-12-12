# Radio Recording Platform

The Radio Recording Platform is a cloud-native platform engineering project built on AWS and Kubernetes.

It demonstrates infrastructure provisioning with Terraform, Amazon EKS, IAM Roles for Service Accounts, containerized Python workloads, S3 storage, Kubernetes Station Leases, Prometheus metrics, Grafana dashboards, fault injection, and operational recovery.

The platform currently generates synthetic recording metadata, uploads it to Amazon S3, and exposes operational and business-health metrics.

> **Design Reference:** [Solution Architecture and Design](docs/design-documentation.md)

## Key Validated Capabilities

- Amazon EKS workload deployment
- Terraform infrastructure provisioning
- IAM Roles for Service Accounts without embedded AWS credentials
- Four dedicated station worker deployments
- Kubernetes coordination Leases
- Lease acquisition and renewal
- Namespace-scoped Lease RBAC
- Prometheus metrics collection
- Grafana operational dashboards
- Recording freshness monitoring
- Recording-gap detection
- Prometheus alert validation
- IRSA failure validation
- End-to-end S3 upload validation
- Kubernetes liveness and readiness probes
- Pod replacement and Lease reacquisition
- Multi-node EKS scheduling

---

# Project Status

| Area | Status |
|---|---|
| AWS infrastructure provisioned with Terraform | ✅ Implemented |
| Amazon EKS cluster and managed node group | ✅ Implemented |
| Containerized Python generator | ✅ Implemented |
| Kubernetes station worker deployments | ✅ Implemented |
| IRSA workload identity | ✅ Implemented |
| Amazon S3 recording delivery | ✅ Implemented |
| Kubernetes Station Leases | ✅ Implemented |
| Station Lease RBAC | ✅ Implemented |
| Lease acquisition and renewal | ✅ Implemented |
| Lease Prometheus metrics | ✅ Implemented |
| Configuration-driven station processing | ✅ Implemented |
| Terraform validation in GitHub Actions | ✅ Implemented |
| Docker build validation in GitHub Actions | ✅ Implemented |
| Prometheus application metrics | ✅ Implemented |
| Grafana dashboards | ✅ Implemented |
| Kubernetes liveness and readiness probes | ✅ Implemented |
| Non-root container execution | ✅ Implemented |
| Operational runbooks | ✅ Implemented |
| Prometheus alert rules | ✅ Implemented |
| Recording freshness monitoring | ✅ Implemented |
| Recording-gap detection | ✅ Implemented |
| Upload retry workflows | ✅ Implemented |
| Recovery backlog monitoring | ✅ Implemented |
| Spool health dashboards | ✅ Implemented |
| Multi-node EKS validation | ✅ Implemented |
| Persistent-volume-backed upload spool | Planned |
| AlertManager integration | Planned |
| Graceful Lease release | ✅ Implemented |
| Fencing tokens | Planned |
| Dedicated recording-gap detection service | Planned |

---

# Architecture

## Implemented Architecture

```text
GitHub
  ├── GitHub Actions
  │     ├── Terraform validation
  │     └── Docker build validation
  │
  └── Terraform
        └── AWS
              ├── VPC
              ├── EKS cluster
              ├── ECR repository
              ├── S3 bucket
              └── IRSA role

EKS: radio-platform
  ├── station-001-worker
  ├── station-002-worker
  ├── station-003-worker
  └── station-004-worker
        │
        ├── Acquire and renew station Lease
        ├── Generate synthetic recording metadata
        ├── Upload through IRSA
        └── Expose metrics and health endpoints
              │
              ▼
           Amazon S3
              │
              ▼
          Prometheus
              │
              ▼
            Grafana
```

Each station is processed by a dedicated Kubernetes Deployment. Kubernetes coordination Leases ensure that each station has a single active Lease holder.

The application uses IRSA to authenticate to AWS services without static credentials stored in Kubernetes.

---

# Station Worker Architecture

Each station worker has its own station identity and Kubernetes pod name:

```text
station-001  -> station-001-worker-<pod-name>
station-002  -> station-002-worker-<pod-name>
station-003  -> station-003-worker-<pod-name>
station-004  -> station-004-worker-<pod-name>
```

The worker startup flow is:

```text
Load station configuration
        │
        ▼
Filter to its configured STATION_ID
        │
        ▼
Start metrics and health server
        │
        ▼
Acquire Kubernetes Lease
        │
        ▼
Start renewal thread
        │
        ▼
Start recording and upload cycle
```

Without a valid Lease, a station worker must not begin generating recordings.

---

# Kubernetes Station Leases

## Lease Naming

Each station uses its station ID as the Kubernetes Lease name:

```text
lease/station-001
lease/station-002
lease/station-003
lease/station-004
```

The Kubernetes API objects are named:

```text
station-001
station-002
station-003
station-004
```

## Lease Parameters

- Current Lease duration: 60 seconds
- Renewal interval: 30 seconds
- Holder identity: `station-<number>-worker-<pod-name>`
- Namespace: `radio-platform`

## Lease Manager

The isolated Lease implementation is located at:

```text
app/lease_manager.py
```

It provides:

- `acquire()`
- `renew()`
- `release()`

The release operation is not yet integrated into application shutdown. It is retained as the foundation for graceful shutdown and Lease release.

## Acquire Behavior

Acquisition:

1. Attempts to create the station Lease.
2. Reads an existing Lease if creation reports a conflict.
3. Checks the existing holder and renewal time.
4. Refuses acquisition while another non-expired holder owns the Lease.
5. Takes over an expired or empty Lease.
6. Uses Kubernetes resource version checks to protect against stale updates.

## Renew Behavior

Renewal:

1. Reads the current Lease.
2. Checks whether this pod is the holder.
3. Updates `renewTime`.
4. Leaves the Lease duration unchanged at 60 seconds.
5. Returns failure if ownership changed or renewal conflicts.

## Release Behavior

Release:

1. Reads the Lease.
2. Confirms this pod is the holder.
3. Clears `holderIdentity`.
4. Updates `renewTime`.
5. Does not delete the Lease object.

## Lease RBAC

`kubernetes/lease-rbac.yaml` creates:

```text
Role: station-lease-manager
RoleBinding: station-lease-manager
Namespace: radio-platform
ServiceAccount: synthetic-generator
```

The Role permits:

```text
get
list
watch
create
update
```

against:

```text
coordination.k8s.io/leases
```

## Lease Validation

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

Describe a station Lease:

```powershell
kubectl describe lease station-001 -n radio-platform
```

The holder identity should use the station worker’s pod name:

```text
station-001-worker-<pod-name>
```

## Lease Metrics

| Metric | Description |
|---|---|
| `lease_acquisition_success_total` | Successful station Lease acquisitions |
| `lease_acquisition_failure_total` | Failed or denied acquisition attempts |
| `lease_renewal_total` | Successful Lease renewals |
| `lease_owner` | Worker-reported ownership state for a station |

Example Prometheus renewals:

```promql
increase(lease_renewal_total[5m])
```

At a 30-second renewal interval, roughly 10 successful renewals per worker may appear over five minutes. Prometheus scrape timing can change the exact result.

## Failover

Deleting a station pod should cause:

```text
Pod deleted
        |
        v
Replacement pod starts
        |
        v
Replacement pod retries Lease acquisition
        |
        v
Lease expires or becomes available
        |
        v
Replacement pod acquires the station Lease
        |
        v
Replacement resumes recording
```

Test with:

```powershell
kubectl delete pod `
  -l station-id=station-003 `
  -n radio-platform
```

The `lease_acquisition_failure_total` metric is cumulative. A large historical count is not necessarily evidence of a current problem. Use a recent `increase()` and inspect the Lease and worker logs to determine current health.

# Graceful Shutdown

Station workers trap:

- SIGTERM
- SIGINT

During shutdown:

1. Stop accepting new work.
2. Mark readiness probe unhealthy.
3. Release station Lease.
4. Exit.

This allows rollouts and pod replacement without waiting for Lease expiry.

---

# Data Flow

```text
Station Worker
      |
      v
Acquire Station Lease
      |
      v
Generate Synthetic Recording
      |
      v
Write JSON Metadata
      |
      v
Create Retry Metadata
      |
      v
Attempt S3 Upload
      |
      +-- Success -> Remove Local File
      |
      +-- Failure -> Retain Local File
                     |
                     v
                 Retry Upload
```

Example recording:

```json
{
  "station_id": "station-001",
  "timestamp": "2026-12-01T06:20:29Z",
  "signal_strength": 92,
  "status": "SUCCESS"
}
```

S3 objects are partitioned by station and date:

```text
station-001/2026/12/01/06/<timestamp>.json
```

---

# Current Spool Storage

The application writes recording metadata to:

```text
/app/output
```

It currently does not mount `kubernetes/persistent-volume-claim.yaml`. Therefore, `/app/output` is container-local and ephemeral.

The claimed persistent volume is named:

```text
generator-storage
```

It uses:

```text
storageClassName: gp2
accessModes:
  - ReadWriteOnce
```

The EBS storage class uses `WaitForFirstConsumer`. The PVC remains Pending until a pod mounts it.

This storage claim has not yet been mounted by the current station worker deployments.

---

# Kubernetes Service and Metrics Scraping

The `synthetic-generator` Service selects all station workers:

```yaml
selector:
  app: station-worker
```

Workers have the following labels:

```text
app: station-worker
station-id: station-001
station-id: station-002
station-id: station-003
station-id: station-004
```

Verify endpoints:

```powershell
kubectl get endpoints synthetic-generator -n radio-platform
kubectl get endpointslices -n radio-platform `
  -l kubernetes.io/service-name=synthetic-generator
```

The Service provides four pod endpoints on port `8000`.

---

# Application Metrics

| Metric | Description |
|---|---|
| `recordings_generated_total` | Total synthetic recordings generated |
| `s3_upload_success_total` | Successful S3 uploads |
| `s3_upload_failure_total` | Failed S3 uploads |
| `latest_recording_timestamp` | Latest generated recording timestamp |
| `latest_successful_upload_timestamp` | Latest successful S3 upload timestamp |
| `upload_duration_seconds` | S3 upload duration |
| `generation_cycle_duration_seconds` | Generation cycle duration |
| `spool_files_pending` | Files waiting for upload |
| `spool_oldest_file_age_seconds` | Age of oldest spool file |
| `upload_retries_total` | Upload retry attempts |
| `lease_acquisition_success_total` | Successful Lease acquisitions |
| `lease_acquisition_failure_total` | Failed Lease acquisition attempts |
| `lease_renewal_total` | Successful Lease renewals |
| `lease_owner` | Worker-reported Lease ownership state |

Health endpoints:

```text
/health/live
/health/ready
/metrics
```

---

# Operational Validation

Validated capabilities include:

- Terraform destroy and recreation
- EKS cluster provisioning
- Multi-node scheduling
- Four station worker deployments
- Station-specific configuration
- Kubernetes Lease acquisition
- Kubernetes Lease renewal
- Station Lease RBAC
- Lease visibility through `kubectl`
- Lease acquisition metrics
- Lease renewal metrics
- Lease owner metrics
- Pod readiness after Lease acquisition
- Pod replacement and Lease reacquisition
- S3 uploads through IRSA
- Prometheus metric scraping
- Grafana dashboard collection
- Prometheus alert lifecycle
- Recording freshness monitoring
- Recording-gap fault injection
- Upload failure testing
- IRSA failure testing
- Pod restart behavior
- Service endpoint discovery
- Kubernetes liveness and readiness probes

---

# Running Locally

Install dependencies:

```powershell
python -m pip install -r app\requirements.txt
```

Run with Leases disabled:

```powershell
$env:LEASES_ENABLED = "false"
$env:UPLOADS_ENABLED = "false"
$env:OUTPUT_DIR = Join-Path $PWD "local-output"
Remove-Item Env:STATION_ID -ErrorAction SilentlyContinue
python app\generator.py
```

This local mode processes all configured stations and does not attempt Lease coordination.

Run with one station in local Lease mode:

```powershell
$env:LEASES_ENABLED = "true"
$env:STATION_ID = "station-001"
$env:POD_NAME = "local-test"
$env:UPLOADS_ENABLED = "false"
python app\generator.py
```

A local Lease test requires a working kubeconfig and RBAC permission to read and update Leases.

---

# Repository Layout

```text
.
├── app/
│   ├── generator.py
│   ├── lease_manager.py
│   ├── requirements.txt
│   ├── Dockerfile
│   └── stations.local.yaml
├── kubernetes/
│   ├── namespace.yaml
│   ├── serviceaccount.yaml
│   ├── lease-rbac.yaml
│   ├── station-worker.yaml
│   ├── service.yaml
│   ├── stations-configmap.yaml
│   └── persistent-volume-claim.yaml
├── observability/
│   ├── dashboards/
│   ├── servicemonitor.yaml
│   └── prometheus-rules.yaml
├── terraform/
├── docs/
│   ├── runbook.md
│   ├── setup-commands.ps1
│   └── design-documentation.md
└── README.md
```

---

# Setup Scripts

The primary setup script is:

```text
docs/setup-commands.ps1
```

It provisions or reconnects infrastructure and deploys:

- Namespace
- Service account
- Lease RBAC
- Station ConfigMap
- Four station workers
- Service
- Monitoring
- Prometheus
- Grafana
- ServiceMonitor
- Prometheus rules

---

# Security and Operational Principles

Implemented controls include:

- IRSA workload authentication
- Namespace-scoped Lease permissions
- Non-root container execution
- Resource requests and limits
- Kubernetes health probes
- Infrastructure as Code
- Private S3 storage
- Prometheus alerting
- Controlled fault-injection testing
- Pod-specific holder identities
- Prometheus and Grafana observability

---

# Current Limitations

- Graceful Lease release is not yet integrated.
- Fencing tokens are not implemented.
- The EBS claim is not currently mounted.
- `/app/output` is ephemeral container storage.
- There is no automatic station registry controller.
- AlertManager notification routing is not implemented.
- The project is not running real radio stream ingestion.

---

# Release Milestones

| Release | Capability |
|---|---|
| v0.5.7 | Alerting, observability, IRSA and health probes |
| v0.6.2 | Recording freshness monitoring |
| v0.6.3 | Recording-gap detection |
| v0.7.0 | Upload recovery concepts and runtime configuration |
| v0.7.1 | Cluster-health dashboards |
| v0.7.4 | Four station workers, Kubernetes Leases and Lease metrics |
| v0.7.5 | Graceful shutdowns enabled |
| v0.8.0 | Split generator file into seperate modules  |

---

# Roadmap

## Phase 1 - Platform Foundation — Complete

- Terraform infrastructure
- Amazon EKS
- Amazon ECR
- Amazon S3
- IRSA integration

## Phase 2 - Observability — Complete

- Prometheus metrics
- Grafana dashboards
- ServiceMonitor integration
- Health endpoints
- Readiness and liveness probes
- Operational dashboards

## Phase 3 - Alerting — Complete

- PrometheusRule definitions
- Controlled alert validation
- Alert lifecycle verification

## Phase 4 - Recording Gap Detection — Complete

- Missing recording detection
- Recording freshness validation
- Recording gap dashboards
- RecordingGapDetected alert
- Fault-injection validation

## Phase 5 - Station Leases — Complete

- Lease RBAC
- One Lease per station
- Lease acquisition
- Lease renewal
- Lease owner metrics
- Acquisition metrics
- Renewal metrics
- Pod replacement validation

## Phase 6 - Graceful Shutdown — Planned

- Lease release
- Pod termination handler
- Renewal shutdown
- Readiness transition
- Holder cleanup

## Phase 7 - Fencing — Planned

- Fencing tokens
- Monotonic lease epochs
- Stale-owner rejection
- Recording write validation
- S3 fencing metadata

# Interview Notes
We discussed the current project state and identified the following areas for architectural evolution.

## 1. NAT Gateway Cost and Streaming Traffic
NAT gateways are useful for small prototypes and low-volume workloads, but they are not always cost-effective for data-heavy streaming or continuous object delivery.

### NAT Gateway Costs - Completed
| Price per NAT gateway ($/hour) | Price per GB data processed ($) |
|---|---|
| $0.05 | $0.05 |

The project will evolve toward an S3 Gateway Endpoint for private S3 access. This reduces the need for S3 traffic to leave the VPC and traverse the NAT gateway.

This was not included in the original design because endpoint restrictions, route-table association, IAM policy interactions, and bucket-policy enforcement add complexity. It is now a planned cost and network optimization.

Benefits for the project include:

- **Reducing NAT Gateway data-processing charges**
- Keeping S3 traffic within AWS private networking
- Reducing public and NAT-egress exposure
- Establishing an endpoint-based bucket-access boundary
- Improving the project’s cost observability
- Providing a practical AWS networking optimisation exercise
- Supporting private-cluster design patterns
- Reducing reliance on Internet Gateway/NAT paths for S3 uploads
- Separating network security from application IAM permissions
- Creating measurable before-and-after cost validation
## 2. Secondary Station Stream Failover
A station can lose its primary signal. The platform should be able to ingest a secondary stream for the same station until the original stream recovers.

The secondary stream should be marked as a fallback source rather than replacing the original station identity.

Recorded segments from both streams should be reconciled after delivery:

Compare overlapping time ranges
Identify sequence gaps
Remove duplicate or overlapping segments
Preserve the original stream when both sources agree
Prefer the original stream after recovery
Retain metadata about source, overlap, and replacement decisions
Surface unresolved gaps through recording-gap metrics
Avoid silently discarding partially differing segments
This improves recording availability, but it introduces ordering, overlap detection, deduplication, and source-authority decisions. It is therefore a later platform feature rather than part of the initial recording manifest or Lease implementation.