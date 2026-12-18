# scripts/deploy-station-controller.ps1
# Install the API first, wait for it to be registered, then deploy the controller.
$ErrorActionPreference = "Stop"

kubectl apply -f kubernetes/station-crd.yaml
if ($LASTEXITCODE -ne 0) { throw "Applying Station CRD failed" }

kubectl wait `
  --for=condition=Established `
  crd/stations.radio.example.com `
  --timeout=60s
if ($LASTEXITCODE -ne 0) { throw "Station CRD was not established" }

# The radio-platform namespace must already exist.
kubectl apply -f kubernetes/station-controller-rbac.yaml
if ($LASTEXITCODE -ne 0) { throw "Applying controller RBAC failed" }

kubectl apply -f kubernetes/station-controller.yaml
if ($LASTEXITCODE -ne 0) { throw "Applying controller Deployment failed" }

kubectl rollout status `
  deployment/station-controller `
  -n radio-platform `
  --timeout=180s
if ($LASTEXITCODE -ne 0) { throw "Controller rollout failed" }

# Apply desired station resources after the API and controller are ready.
kubectl apply -f kubernetes/stations/
if ($LASTEXITCODE -ne 0) { throw "Applying Station resources failed" }

kubectl get stations -n radio-platform
kubectl get deployments -n radio-platform
kubectl logs deployment/station-controller -n radio-platform --tail=50