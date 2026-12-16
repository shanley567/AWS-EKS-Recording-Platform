# Radio Recording Platform

The Radio Recording Platform is a cloud-native platform engineering project built on AWS and Kubernetes.

It demonstrates infrastructure provisioning with Terraform, Amazon EKS, IAM Roles for Service Accounts, containerized Python workloads, S3 storage, Kubernetes Station Leases, recording manifests, fencing generations, Prometheus metrics, and Grafana dashboards.

The platform currently generates synthetic recording metadata, writes recording sidecars and manifests, uploads recordings to Amazon S3, and exposes operational and business-health metrics.

> **Design Reference:** [Solution Architecture and Design](docs/design-documentation.md)

## Key Validated Capabilities

- Amazon EKS workload deployment
- Terraform infrastructure provisioning
- IAM Roles for Service Accounts without embedded AWS credentials
- Four dedicated station worker deployments
- Kubernetes coordination Leases
- Lease acquisition and renewal
- Namespace-scoped Lease RBAC
- Lease ownership generations
- Worker-side stale-worker rejection
- Recording generation and retry metadata
- Recording manifests and SHA-256 integrity validation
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
- Graceful Lease release

---

# Project Status

| Area                                                 | Status         |
| ---------------------------------------------------- | -------------- |
| AWS infrastructure provisioned with Terraform        | ✅ Implemented |
| Amazon EKS cluster and managed node group            | ✅ Implemented |
| Containerized Python generator                       | ✅ Implemented |
| Kubernetes station worker deployments                | ✅ Implemented |
| IRSA workload identity                               | ✅ Implemented |
| Amazon S3 recording delivery                         | ✅ Implemented |
| Kubernetes Station Leases                            | ✅ Implemented |
| Station Lease RBAC                                   | ✅ Implemented |
| Lease acquisition and renewal                        | ✅ Implemented |
| Lease ownership generations                          | ✅ Implemented |
| Worker-side stale-worker rejection                   | ✅ Implemented |
| Recording manifests                                  | ✅ Implemented |
| Manifest SHA-256 validation                          | ✅ Implemented |
| Lease and recording Prometheus metrics               | ✅ Implemented |
| Configuration-driven station processing              | ✅ Implemented |
| Terraform validation in GitHub Actions               | ✅ Implemented |
| Docker build validation in GitHub Actions            | ✅ Implemented |
| Prometheus application metrics                       | ✅ Implemented |
| Grafana dashboards                                   | ✅ Implemented |
| Kubernetes liveness and readiness probes             | ✅ Implemented |
| Non-root container execution                         | ✅ Implemented |
| Graceful Lease release                               | ✅ Implemented |
| Operational runbooks                                 | ✅ Implemented |
| Prometheus alert rules                               | ✅ Implemented |
| Recording freshness monitoring                       | ✅ Implemented |
| Recording-gap detection                              | ✅ Implemented |
| Upload retry workflows                               | ✅ Implemented |
| Recovery backlog monitoring                          | ✅ Implemented |
| Spool health dashboards                              | ✅ Implemented |
| Multi-node EKS validation                            | ✅ Implemented |
| Persistent-volume-backed upload spool                | Planned        |
| AlertManager integration                             | Planned        |
| Storage-side conditional fencing                     | Planned        |
| S3 Gateway Endpoint                                  | ✅ Implemented |
| Dynamic station controller                           | ✅ Implemented |
| Multi-AZ recovery                                    | Planned        |
| Network Policy enforcement                           | Planned        |
| Image signing and admission verification             | Planned        |
| Trivy and OPA/Gatekeeper controls                    | Planned        |
| Secret rotation                                      | Planned        |
| Dedicated recording-gap reconciliation service       | Planned        |
| Secondary-stream failover and overlap reconciliation | Planned        |

---

# Architecture

## Implemented Architecture

```text
GitHub
  ├── GitHub Actions
  │     ├── Terraform validation
  │     ├── Docker build validation
  │     └── Python/Pytest validation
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
        ├── Track Lease ownership generation
        ├── Reject stale ownership
        ├── Generate synthetic recording metadata
        ├── Create retry and manifest sidecars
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

Each station is processed by a dedicated Kubernetes Deployment. Kubernetes coordination Leases ensure that each station has one active worker.

The application uses IRSA to authenticate to AWS without static credentials stored in Kubernetes.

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
Observe ownership generation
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

Application shutdown stops new work and Lease renewal, marks readiness unhealthy, and releases the Lease when the worker still owns it.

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

| Metric                              | Description                                   |
| ----------------------------------- | --------------------------------------------- |
| `lease_acquisition_success_total` | Successful station Lease acquisitions         |
| `lease_acquisition_failure_total` | Failed or denied acquisition attempts         |
| `lease_renewal_total`             | Successful Lease renewals                     |
| `lease_owner`                     | Worker-reported ownership state for a station |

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

# Fencing Tokens & Ownership Generations

Used Lease.spec.leaseTransitions as a station Lease ownership generation.

## Generation Behavior

- A new Lease begins with generation 0.
- A renewal preserves the current generation.
- Taking over another holder advances the generation.
- Reacquiring a released Lease advances the generation.
- A worker must verify both its holder identity and generation before processing.
- A worker that cannot verify current ownership stops recording and becomes non-ready.

## Lease Parameters

- Lease duration: 60 seconds
- Renewal interval: 30 seconds
- Holder identity: `station-<number>-worker-<pod-name>`
- Namespace: `radio-platform`
- Generation source: `Lease.spec.leaseTransitions`

## Generation-Related Metrics

| Metric	Description
| lease_ownership_generation	Ownership generation observed by the station worker
| lease_takeover_total	Successful acquisitions that advanced the generation
| lease_stale_rejection_total	Work rejected because ownership was stale or uncertain
| lease_acquisition_success_total	Successful station Lease acquisitions
| lease_acquisition_failure_total	Failed or denied acquisition attempts

# Recording Metadata

Recordings and retry metadata carry the current generation.

Example recording:

```text
{
  "schema_version": 2,
  "station_id": "station-001",
  "station_name": "BBC Radio 1",
  "country": "UK",
  "genre": "Music",
  "timestamp": "2026-12-02T16:28:49.425515+00:00",
  "ownership_generation": 2,
  "signal_strength": 87,
  "status": "SUCCESS"
}
```

Example retry metadata:

```text
{
  "retry_count": 0,
  "created_at": "2026-12-02T16:28:49+00:00",
  "next_attempt": "2026-12-02T16:28:49+00:00",
  "ownership_generation": 2
}
```

# Recording Manifests

A recording manifest describes a recording and serves as its completion marker.

## Manifest Responsibilities

- Stable recording ID
- Station identity
- Recording creation timestamp
- Ownership generation
- Recording byte size
- SHA-256 checksum
- S3 object key
- Manifest schema version

Example manifest:

```JSON
{
  "manifest_schema_version": 1,
  "recording_id": "1796228929425605256-g2",
  "station_id": "station-001",
  "created_at": "2026-12-02T16:28:49.425515+00:00",
  "size_bytes": 248,
  "sha256": "<recording SHA-256>",
  "ownership_generation": 2,
  "s3_object_key": "station-001/2026/12/02/16/1796228929425605256-g2.json"
}
```

## Manifest Upload Flow

```text
Generate recording
        │
        ▼
Write recording JSON
        │
        ▼
Calculate checksum and size
        │
        ▼
Write local manifest sidecar
        │
        ▼
Upload recording object
        │
        ▼
Upload manifest object
        │
        ▼
Remove local recording, retry, and manifest files
```

The recording object is uploaded first. The manifest is uploaded last, making its presence the completion marker.

The S3 layout is:

```text
station-001/<year>/<month>/<day>/<hour>/<recording>.json
station-001/<year>/<month>/<day>/<hour>/<recording>.json.manifest.json
```

# Kubernetes Station Leases

## Lease Naming

Each station uses its station ID as the Kubernetes Lease name:

```text
lease/station-001
lease/station-002
lease/station-003
lease/station-004
```

## Lease Parameters

- Current Lease duration: `60 seconds`
- Renewal interval: `30 seconds`
- Holder identity: `station-<number>-worker-<pod-name>`
- Namespace: `radio-platform`

## Lease Manager

The Lease implementation is located at:

```text
app/lease_manager.py
```

It provides:

- `acquire()`
- `renew()`
- `release()`
- Current-generation verification
- Holder identity verification
- Takeover tracking

## Lease RBAC

kubernetes/lease-rbac.yaml creates:

```text
Role: station-lease-manager
RoleBinding: station-lease-manager
Namespace: radio-platform
ServiceAccount: synthetic-generator
```

The role permits:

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

## Graceful Shutdown

Station workers handle:

- SIGTERM
- SIGINT

During shutdown:

- Readiness becomes unhealthy.
- New work stops.
- The renewal thread stops.
- The worker releases its Lease if it still owns the current holder identity.
- The pod exits.
- The existing Lease leaseTransitions value is preserved after graceful release. A replacement still advances ownership when it takes over.

# Data Flow

```text
Station Worker
      |
      v
Acquire Station Lease
      |
      v
Verify Ownership Generation
      |
      v
Generate Synthetic Recording
      |
      v
Write JSON Recording
      |
      v
Create Manifest and Retry Metadata
      |
      v
Validate Manifest
      |
      v
Attempt S3 Upload
      |
      +-- Success -> Upload Manifest -> Remove Local Files
      |
      +-- Failure -> Retain Recording, Manifest and Retry Metadata
                      |
                      +-- Retry with Backoff
                      |
                      +-- Stale Generation -> Quarantine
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

| Metric                                 | Description                           |
| -------------------------------------- | ------------------------------------- |
| `recordings_generated_total`         | Total synthetic recordings generated  |
| `s3_upload_success_total`            | Successful S3 uploads                 |
| `s3_upload_failure_total`            | Failed S3 uploads                     |
| `latest_recording_timestamp`         | Latest generated recording timestamp  |
| `latest_successful_upload_timestamp` | Latest successful S3 upload timestamp |
| `upload_duration_seconds`            | S3 upload duration                    |
| `generation_cycle_duration_seconds`  | Generation cycle duration             |
| `spool_files_pending`                | Files waiting for upload              |
| `spool_oldest_file_age_seconds`      | Age of oldest spool file              |
| `upload_retries_total`               | Upload retry attempts                 |
| `lease_acquisition_success_total`    | Successful Lease acquisitions         |
| `lease_acquisition_failure_total`    | Failed Lease acquisition attempts     |
| `lease_renewal_total`                | Successful Lease renewals             |
| `lease_owner`                        | Worker-reported Lease ownership state |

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
- Replacement pod station-001 acquisition
- Lease takeover from generation 1 to generation 2
- Worker reporting its acquired generation
- Renewals preserving generation 2
- Recording filenames containing the generation
- Recording JSON containing "ownership_generation": 2
- S3 object metadata containing ownership-generation: "2"
- Successful S3 upload after takeover
- One active holder for a station Lease
- Manifest JSON creation
- Manifest JSON round trips
- SHA-256 checksum generation
- Recording byte-size validation
- Modified-recording rejection
- Missing manifest field rejection
- Unsupported manifest schema rejection
- Recording upload before manifest publication
- Local and S3 object key consistency
- Ownership generation consistency across recording and manifest
- Legacy pre-manifest spool files retained for manual migration

---

# Running Locally

Install dependencies:

```powershell
python -m pip install -r app\requirements.txt
python -m pip install pytest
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
│   ├── worker.py
│   ├── config.py
│   ├── runtime_state.py
│   ├── health_server.py
│   ├── metrics.py
│   ├── lease_manager.py
│   ├── ownership.py
│   ├── recordings.py
│   ├── manifest.py
│   ├── requirements.txt
│   ├── Dockerfile
│   ├── stations.local.yaml
│   └── tests/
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

- The EBS claim is not currently mounted.
- `/app/output` is ephemeral container storage.
- AlertManager notification routing is not implemented.
- The project is not running real radio stream ingestion.
- S3 traffic to the recordings bucket uses an S3 Gateway Endpoint associated with the private route tables.
- Storage-side conditional fencing is not implemented; stale ownership is rejected by workers.
- Secondary-stream failover and overlap/gap reconciliation are not implemented.

---

# Release Milestones

| Release | Capability                                                |
| ------- | --------------------------------------------------------- |
| v0.5.7  | Alerting, observability, IRSA and health probes           |
| v0.6.2  | Recording freshness monitoring                            |
| v0.6.3  | Recording-gap detection                                   |
| v0.7.0  | Upload recovery concepts and runtime configuration        |
| v0.7.1  | Cluster-health dashboards                                 |
| v0.7.4  | Four station workers, Kubernetes Leases and Lease metrics |
| v0.7.5  | Graceful shutdowns enabled                                |
| v0.8.0  | Split generator into separate modules                     |
| v0.8.1  | Fencing tokens and ownership generations                  |
| v0.8.2  | Recording manifests                                       |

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

## Phase 6 - Graceful Shutdown — Complete

- Lease release
- SIGTERM and SIGINT handling
- Renewal shutdown
- Readiness transition
- Lease holder cleanup

## Phase 7 - Initial Fencing Foundation — Complete

- Lease transition count used as an ownership generation
- Stale-holder checks
- Generation-aware recording and retry metadata
- Generation metrics and takeover tracking
- Generation-aware S3 object metadata
- Quarantine for stale spool items

## Phase 11 - Fencing Tokens and Ownership Generations — Complete

- Preserve the ownership generation through Lease renewals.
- Advance the generation when ownership changes.
- Reject stale holders before recording or spool processing.
- Include generation data in recordings, retry metadata, and manifests.
- Validate takeover and replacement-worker behavior.

## Phase 12 - Recording Manifests — Complete

- Create versioned manifests with stable recording IDs.
- Record the S3 object key, byte size, SHA-256 checksum, and ownership generation.
- Validate recording integrity against its manifest.
- Upload the recording before publishing its manifest completion marker.
- Keep local recording and sidecar files until both uploads succeed.
- Preserve legacy spool recordings that have no manifest for review or migration.
- Add pytest coverage for manifest creation, parsing, and integrity validation.

## Phase 13 - Network and Cost Optimisation — In Progress

- Add an S3 Gateway Endpoint and associate it with the relevant private route tables. **Implemented.**
- Restrict S3 bucket access to approved VPC endpoints where appropriate.
- Validate private S3 connectivity and endpoint policy behavior.
- Measure NAT data-processing cost and traffic before and after the change.
- Document cost, security, and architecture trade-offs.

## Phase 14 - Dynamic Station Controller — In Progress

Implemented and verified in the development EKS cluster:

- Station custom resources reconcile into per-station ConfigMaps and worker Deployments.
- Synthetic station configuration can omit `stream_url`.
- Station 005 and Station 006 workers became Ready and uploaded recording and manifest objects.
- Deleting the Station 005 worker pod caused Kubernetes to replace it; the replacement took over the Lease at generation 1 and resumed uploads.

Remaining validation before calling Phase 14 complete:

- Add automated tests for controller reconciliation idempotency, invalid Station specs, and safe deletion/ownership behavior.
- Confirm controller health and metrics are exposed and collected as intended.
- Document and validate deletion behavior for a Station custom resource.

Real-stream capture and secondary-stream failover are out of scope for this synthetic-only phase.

## Phase 15 - Multi-AZ Recovery and Durable Spool — Planned

- Add topology-aware worker scheduling and disruption handling.
- Design and implement durable spool storage.
- Validate pod, node, and Availability Zone recovery.
- Measure recovery time and recording gaps during failure tests.
- Plan standby capacity for secondary station streams.

## Phase 16 - Security Hardening — Planned

- Enforce Kubernetes Network Policies.
- Add image scanning, signing, and admission verification.
- Tighten IRSA, Lease, and S3 permissions.
- Add secret rotation procedures and CI/SBOM policy gates.
- Investigate storage-side conditional fencing to reject stale writes.

## Phase 17 - SRE and Platform Excellence — Planned

- Define recording availability, upload success, freshness, and Lease recovery SLOs.
- Add AlertManager routing, error budgets, and operational procedures.
- Improve cost dashboards, capacity planning, and unit-cost tracking.
- Build recording-gap and secondary-stream overlap reconciliation.
- Add multi-environment deployment and production promotion practices.

# Interview Notes

We discussed the current project and identified two areas for future development.

## 1. NAT Gateway Cost and Streaming Traffic - Completed

### NAT Gateway Costs

| Price per NAT gateway ($/hour) | Price per GB data processed ($) |       |
| ------------------------------------------------------------------ | ----- |
| $0.05                                                              | $0.05 |

Terraform now creates an S3 Gateway Endpoint associated with the VPC's private route tables. Its endpoint policy permits the S3 actions needed for recording uploads and multipart uploads. S3 traffic to the recordings bucket uses this private path rather than traversing a NAT Gateway.
NAT Gateways are useful for prototypes and low-volume workloads, but their hourly and data-processing charges can become significant for larger, continuously streaming workloads.

Expected project benefits:

- Reduce NAT Gateway data-processing charges for S3 traffic.
- Keep S3 access on AWS private networking paths.
- Reduce dependence on NAT egress for recording uploads.
- Add an endpoint-based control point for S3 access.
- Measure and document cost and network changes.
- Demonstrate private-cluster networking and endpoint policy design.

Remaining Phase 13 work includes validating private S3 connectivity, measuring NAT traffic and costs, and considering any bucket-policy restrictions.

## 2. Secondary Station Stream Failover

If a station's primary stream drops, a secondary stream for the same station could supply recordings until the primary recovers. The source should be identified as a fallback, not treated as a different station.

After recovery, segments from the two sources need reconciliation to detect gaps and overlap. The platform should compare time ranges, remove duplicates, prefer the primary source when it is available, retain source and reconciliation metadata, and surface unresolved differences rather than silently discarding them.

This capability is not implemented. Source registration and lifecycle management belong in Phase 14; multi-source capacity and recovery validation belong in Phase 15; gap and overlap reconciliation is planned under Phase 17.
