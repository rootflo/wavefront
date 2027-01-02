{{- define "wavefront.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Truncated to 41 so "<fullname>-postgresql" and "<fullname>-localstack" stay within
52 characters: a StatefulSet's name goes into a label value with a hash appended,
and a longer name stops its pods from being created.
*/}}
{{- define "wavefront.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 41 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 41 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 41 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "wavefront.selectorLabels" -}}
app.kubernetes.io/name: {{ include "wavefront.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
API version of an Istio security resource: (dict "root" $ "kind" "PeerAuthentication")
Istio before 1.22 may serve a kind only as v1beta1, which has the same spec for the
resources used here. Defaults to v1 when the cluster's API versions are unknown, as
in a plain "helm template".
*/}}
{{- define "wavefront.istioSecurityApiVersion" -}}
{{- $versions := .root.Capabilities.APIVersions }}
{{- $v1 := printf "security.istio.io/v1/%s" .kind }}
{{- $v1beta1 := printf "security.istio.io/v1beta1/%s" .kind }}
{{- if and ($versions.Has $v1beta1) (not ($versions.Has $v1)) -}}
security.istio.io/v1beta1
{{- else -}}
security.istio.io/v1
{{- end }}
{{- end }}

{{- define "wavefront.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{ include "wavefront.selectorLabels" . }}
app.kubernetes.io/version: {{ .root.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
app.kubernetes.io/part-of: wavefront
{{- end }}

{{- define "wavefront.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "wavefront.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{- define "wavefront.secretName" -}}
{{- default (include "wavefront.fullname" .) .Values.secrets.existingSecret }}
{{- end }}

{{/* An env entry read from the chart's Secret: (dict "root" $ "name" "X" "key" "y") */}}
{{- define "wavefront.secretEnv" -}}
- name: {{ .name }}
  valueFrom:
    secretKeyRef:
      name: {{ include "wavefront.secretName" .root }}
      key: {{ .key }}
{{- end }}

{{/* ---------------------------------------------------------------- URLs */}}

{{/* (dict "root" $ "key" "floconsole" "port" 8002) */}}
{{- define "wavefront.publicUrl" -}}
{{- $v := .root.Values }}
{{- $host := index $v.ingress.hosts .key }}
{{- if index $v.publicUrls .key }}
{{- index $v.publicUrls .key | trimSuffix "/" }}
{{- else if and $v.ingress.enabled $host }}
{{- printf "%s://%s" (ternary "https" "http" (not (empty $v.ingress.tls))) $host }}
{{- else }}
{{- printf "http://localhost:%d" (int .port) }}
{{- end }}
{{- end }}

{{- define "wavefront.webUrl" -}}
{{ include "wavefront.publicUrl" (dict "root" . "key" "web" "port" 3000) }}
{{- end }}
{{- define "wavefront.floconsoleUrl" -}}
{{ include "wavefront.publicUrl" (dict "root" . "key" "floconsole" "port" 8002) }}
{{- end }}
{{- define "wavefront.flowareUrl" -}}
{{ include "wavefront.publicUrl" (dict "root" . "key" "floware" "port" 8001) }}
{{- end }}
{{- define "wavefront.callProcessingUrl" -}}
{{ include "wavefront.publicUrl" (dict "root" . "key" "callProcessing" "port" 8004) }}
{{- end }}

{{/* In-cluster URLs */}}
{{- define "wavefront.flowareInternalUrl" -}}
http://{{ include "wavefront.fullname" . }}-floware:{{ .Values.floware.service.port }}
{{- end }}

{{- define "wavefront.callProcessingInternalUrl" -}}
{{- if .Values.callProcessing.enabled -}}
http://{{ include "wavefront.fullname" . }}-call-processing:{{ .Values.callProcessing.service.port }}
{{- end }}
{{- end }}

{{- define "wavefront.inferenceUrl" -}}
{{- if .Values.inferenceApp.enabled -}}
http://{{ include "wavefront.fullname" . }}-inference-app:{{ .Values.inferenceApp.service.port }}
{{- else -}}
{{ .Values.inferenceApp.externalUrl }}
{{- end }}
{{- end }}

{{- define "wavefront.localstackUrl" -}}
http://{{ include "wavefront.fullname" . }}-localstack:4566
{{- end }}

{{/* ----------------------------------------------- Settings for backends */}}

{{/* Connection settings as YAML, whichever of in-cluster or external is used. */}}
{{- define "wavefront.database" -}}
{{- if .Values.postgresql.enabled }}
host: {{ include "wavefront.fullname" . }}-postgresql
port: 5432
username: postgres
sslMode: ""
{{- else }}
host: {{ required "database.host is required when postgresql.enabled is false" .Values.database.host | quote }}
port: {{ .Values.database.port }}
username: {{ .Values.database.username | quote }}
sslMode: {{ .Values.database.sslMode | quote }}
{{- end }}
{{- end }}

{{- define "wavefront.redis" -}}
{{- if .Values.redis.enabled }}
host: {{ include "wavefront.fullname" . }}-redis
port: 6379
auth: true
tls: false
db: 0
{{- else }}
host: {{ required "externalRedis.host is required when redis.enabled is false" .Values.externalRedis.host | quote }}
port: {{ .Values.externalRedis.port }}
auth: {{ .Values.externalRedis.auth }}
tls: {{ .Values.externalRedis.tls }}
db: {{ .Values.externalRedis.db }}
{{- end }}
{{- end }}

{{- define "wavefront.localstackArn" -}}
arn:aws:kms:us-east-1:000000000000:key/{{ . }}
{{- end }}

{{/* Fixed IDs of the LocalStack keys. Identifiers, not secrets. */}}
{{- define "wavefront.localstackKeyIds" -}}
flowareSigning: 00000000-0000-0000-0000-00000000519e
consoleSigning: 00000000-0000-0000-0000-00000000c519
encryption: 00000000-0000-0000-0000-00000000e0c1
{{- end }}

{{- define "wavefront.cloud" -}}
{{- if .Values.localstack.enabled }}
{{- $ids := include "wavefront.localstackKeyIds" . | fromYaml }}
provider: aws
region: us-east-1
bucket: application-bucket
ragQueue: {{ include "wavefront.localstackUrl" . }}/queue/us-east-1/000000000000/rag-ingestion-queue
kms:
  flowareSigningKey: {{ include "wavefront.localstackArn" $ids.flowareSigning }}
  consoleSigningKey: {{ include "wavefront.localstackArn" $ids.consoleSigning }}
  encryptionKey: {{ include "wavefront.localstackArn" $ids.encryption }}
{{- else }}
{{- toYaml .Values.cloud }}
{{- end }}
{{- end }}

{{/* ------------------------------------------------------- Env variables */}}

{{/*
APP_ENV decides how services trust each other: "production" accepts only mesh
identities, anything else accepts the shared secret. "dev" is never used: it
publishes the API docs.
*/}}
{{- define "wavefront.env.serviceAuth" -}}
{{- if eq .Values.serviceAuth.mode "mesh" }}
- name: APP_ENV
  value: production
- name: MTLS_ALLOWED_NAMESPACES
  value: {{ prepend .Values.serviceAuth.mesh.extraAllowedNamespaces .Release.Namespace | uniq | join "," | quote }}
{{- else }}
- name: APP_ENV
  value: self-hosted
{{ include "wavefront.secretEnv" (dict "root" . "name" "PASSTHROUGH_SECRET" "key" "passthrough-secret") }}
# No mesh vouches for the client certificate header here, so trust none.
- name: MTLS_ALLOWED_NAMESPACES
  value: ""
{{- end }}
{{- end }}

{{- define "wavefront.env.cloud" -}}
{{- $cloud := include "wavefront.cloud" . | fromYaml }}
- name: CLOUD_PROVIDER
  value: {{ $cloud.provider | quote }}
- name: CLOUD_REGION
  value: {{ $cloud.region | quote }}
{{- if eq $cloud.provider "aws" }}
- name: AWS_DEFAULT_REGION
  value: {{ $cloud.region | quote }}
{{- end }}
{{- with $cloud.projectId }}
- name: CLOUD_PROJECT_ID
  value: {{ . | quote }}
{{- end }}
{{- with $cloud.storageAccountUrl }}
- name: STORAGE_ACCOUNT_URL
  value: {{ . | quote }}
{{- end }}
{{- with $cloud.kms.keyRing }}
- name: KMS_KEY_RING
  value: {{ . | quote }}
{{- end }}
{{- with $cloud.kms.keyVaultUrl }}
- name: KMS_KEY_VAULT_URL
  value: {{ . | quote }}
{{- end }}
{{- if .Values.localstack.enabled }}
- name: AWS_ENDPOINT_URL
  value: {{ include "wavefront.localstackUrl" . }}
# LocalStack accepts any credentials; the AWS SDK just needs some.
- name: AWS_ACCESS_KEY_ID
  value: test
- name: AWS_SECRET_ACCESS_KEY
  value: test
{{- end }}
{{- end }}

{{/* (dict "root" $ "prefix" "DB_" "name" "floware") */}}
{{- define "wavefront.env.database" -}}
{{- $db := include "wavefront.database" .root | fromYaml }}
- name: {{ .prefix }}HOST
  value: {{ $db.host | quote }}
- name: {{ .prefix }}PORT
  value: {{ $db.port | quote }}
- name: {{ .prefix }}NAME
  value: {{ .name | quote }}
- name: {{ .prefix }}USERNAME
  value: {{ $db.username | quote }}
{{ include "wavefront.secretEnv" (dict "root" .root "name" (printf "%sPASSWORD" .prefix) "key" "postgres-password") }}
{{- with $db.sslMode }}
- name: PGSSLMODE
  value: {{ . | quote }}
{{- end }}
{{- end }}

{{- define "wavefront.env.redis" -}}
{{- $redis := include "wavefront.redis" . | fromYaml }}
- name: REDIS_PROTOCOL
  value: {{ ternary "rediss" "redis" $redis.tls }}
- name: REDIS_HOST
  value: {{ $redis.host | quote }}
- name: REDIS_PORT
  value: {{ $redis.port | quote }}
- name: REDIS_DB
  value: {{ $redis.db | quote }}
{{- if $redis.auth }}
{{ include "wavefront.secretEnv" (dict "root" . "name" "REDIS_PASSWORD" "key" "redis-password") }}
{{- end }}
{{- end }}

{{/* After wavefront.env.redis: $(REDIS_PASSWORD) must already be defined. */}}
{{- define "wavefront.env.celery" -}}
{{- $redis := include "wavefront.redis" . | fromYaml }}
{{- $auth := ternary ":$(REDIS_PASSWORD)@" "" $redis.auth }}
{{- $query := ternary "?ssl_cert_reqs=required" "" $redis.tls }}
{{- $url := printf "%s://%s%s:%d/%d%s" (ternary "rediss" "redis" $redis.tls) $auth $redis.host (int $redis.port) (int $redis.db) $query }}
- name: CELERY_BROKER_URL
  value: {{ $url | quote }}
- name: CELERY_RESULT_BACKEND
  value: {{ $url | quote }}
- name: CELERY_QUEUE_NAME
  value: {{ .Values.floware.queueName | quote }}
{{- end }}

{{- define "wavefront.env.telemetry" -}}
{{- with .root.Values.telemetry.otlpEndpoint }}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ . | quote }}
- name: OTEL_SERVICE_NAME
  value: {{ include "wavefront.fullname" $.root }}-{{ $.component }}
{{- end }}
{{- end }}

{{/* What floware and the Celery worker must agree on: they run the same code. */}}
{{- define "wavefront.env.flowareShared" -}}
{{- $cloud := include "wavefront.cloud" . | fromYaml }}
{{ include "wavefront.env.serviceAuth" . }}
{{ include "wavefront.env.database" (dict "root" . "prefix" "DB_" "name" .Values.database.flowareName) }}
{{ include "wavefront.env.redis" . }}
{{ include "wavefront.env.celery" . }}
{{ include "wavefront.env.cloud" . }}
- name: APPLICATION_BUCKET
  value: {{ required "cloud.bucket is required when localstack.enabled is false" $cloud.bucket | quote }}
- name: KMS_ENCRYPTION_KEY
  value: {{ required "cloud.kms.encryptionKey is required when localstack.enabled is false" $cloud.kms.encryptionKey | quote }}
{{- with $cloud.kms.encryptionKeyVersion }}
- name: KMS_ENCRYPTION_KEY_VERSION
  value: {{ . | quote }}
{{- end }}
- name: KMS_SIGNING_KEY
  value: {{ required "cloud.kms.flowareSigningKey is required when localstack.enabled is false" $cloud.kms.flowareSigningKey | quote }}
{{- with $cloud.kms.flowareSigningKeyVersion }}
- name: KMS_SIGNING_KEY_VERSION
  value: {{ . | quote }}
{{- end }}
- name: APP_NAME
  value: {{ .Values.floware.appName | quote }}
- name: LOG_LEVEL
  value: {{ .Values.floware.logLevel | quote }}
- name: FLOWARE_BASE_URL
  value: {{ include "wavefront.flowareInternalUrl" . }}
- name: ROOTFLO_BASE_URL
  value: {{ include "wavefront.flowareInternalUrl" . }}/floware
{{- with include "wavefront.callProcessingInternalUrl" . }}
- name: CALL_PROCESSING_BASE_URL
  value: {{ . }}
{{- end }}
{{- with .Values.hermesUrl }}
- name: HERMES_URL
  value: {{ . | quote }}
{{- end }}
{{- end }}

{{/*
Merge env lists. A later entry replaces an earlier one with the same name in
place, because Kubernetes does not merge duplicate names reliably on upgrade.
(dict "base" "<yaml list>" "extra" (list $list1 $list2))
*/}}
{{- define "wavefront.mergeEnv" -}}
{{- $order := list }}
{{- $byName := dict }}
{{- range concat (list (.base | fromYamlArray)) .extra }}
{{- range . }}
{{- if not (hasKey $byName .name) }}{{- $order = append $order .name }}{{- end }}
{{- $_ := set $byName .name . }}
{{- end }}
{{- end }}
{{- range $order }}
- {{ toYaml (get $byName .) | nindent 2 | trim }}
{{- end }}
{{- end }}

{{/* ----------------------------------------------------------- Workloads */}}

{{/*
Node selector for a pod that runs a Wavefront image, limited to the images'
architecture: (dict "root" $ "values" <the service's values section>)
*/}}
{{- define "wavefront.nodeSelector" -}}
{{- $selector := default .root.Values.nodeSelector .values.nodeSelector }}
{{- with .root.Values.imageArch }}
{{- $selector = merge (dict) (default dict $selector) (dict "kubernetes.io/arch" .) }}
{{- end }}
{{- toYaml $selector }}
{{- end }}

{{/*
A Deployment, plus its Service when it listens on a port.
  root        the chart context
  component   kebab-case name, used in resource names and labels
  values      the service's values section
  env         YAML list
  command, workingDir   omit to use the image's own
  port, probePath   omit for workers
  dbInit      "floware" or "floconsole": prepare that database first
  shm         true for a memory-backed /dev/shm
*/}}
{{- define "wavefront.workload" -}}
{{- $root := .root }}
{{- $v := .values }}
{{- $name := printf "%s-%s" (include "wavefront.fullname" $root) .component }}
{{- $labelArgs := dict "root" $root "component" .component }}
{{- $mesh := eq $root.Values.serviceAuth.mode "mesh" }}
{{- $isPython := ne .component "web" }}
{{- $image := printf "%s:%s" $v.image.repository (default $root.Chart.AppVersion $v.image.tag) }}
{{- $extraEnv := list (default list $v.extraEnv) }}
{{- $envFrom := default list $v.extraEnvFrom }}
{{- if $isPython }}
{{- $extraEnv = prepend $extraEnv $root.Values.extraEnv }}
{{- $envFrom = concat $root.Values.extraEnvFrom $envFrom }}
{{- end }}
{{- $env := include "wavefront.mergeEnv" (dict "base" .env "extra" $extraEnv) | trim }}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ $name }}
  labels:
    {{- include "wavefront.labels" $labelArgs | nindent 4 }}
spec:
  {{- if not $v.autoscaling.enabled }}
  replicas: {{ $v.replicas }}
  {{- end }}
  selector:
    matchLabels:
      {{- include "wavefront.selectorLabels" $labelArgs | nindent 6 }}
  template:
    metadata:
      labels:
        {{- $podLabels := merge (dict) (default dict $v.podLabels) $root.Values.podLabels }}
        {{- if $mesh }}{{- $_ := set $podLabels "sidecar.istio.io/inject" "true" }}{{- end }}
        {{- include "wavefront.labels" $labelArgs | nindent 8 }}
        {{- with $podLabels }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      {{- $podAnnotations := merge (dict) (default dict $v.podAnnotations) $root.Values.podAnnotations }}
      {{- if $mesh }}
      {{- $db := include "wavefront.database" $root | fromYaml }}
      {{- $redis := include "wavefront.redis" $root | fromYaml }}
      {{- /* Init containers run before the sidecar, so the database must bypass it. */}}
      {{- $podAnnotations = merge $podAnnotations (dict "traffic.sidecar.istio.io/excludeOutboundPorts" (printf "%d,%d" (int $db.port) (int $redis.port)) "proxy.istio.io/config" "holdApplicationUntilProxyStarts: true") }}
      {{- end }}
      {{- if .dbInit }}
      {{- $_ := set $podAnnotations "checksum/db-init" ($root.Files.Get "files/db_init.py" | sha256sum) }}
      {{- end }}
      {{- with $podAnnotations }}
      annotations:
        {{- toYaml . | nindent 8 }}
      {{- end }}
    spec:
      serviceAccountName: {{ include "wavefront.serviceAccountName" $root }}
      automountServiceAccountToken: false
      # Service variables such as REDIS_PORT=tcp://... would shadow settings.
      enableServiceLinks: false
      {{- with $root.Values.imagePullSecrets }}
      imagePullSecrets:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with $v.terminationGracePeriodSeconds }}
      terminationGracePeriodSeconds: {{ . }}
      {{- end }}
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
        seccompProfile:
          type: RuntimeDefault
      {{- if .dbInit }}
      initContainers:
        - name: db-init
          image: {{ $image | quote }}
          imagePullPolicy: {{ $v.image.pullPolicy }}
          command: ["/app/.venv/bin/python", "/wavefront/db_init.py", {{ .dbInit | quote }}]
          env:
            - name: WAVEFRONT_CREATE_DATABASE
              value: {{ or $root.Values.postgresql.enabled $root.Values.database.create | quote }}
            {{- $env | nindent 12 }}
          {{- with $envFrom }}
          envFrom:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
          resources:
            {{- toYaml $v.resources | nindent 12 }}
          volumeMounts:
            - name: db-init
              mountPath: /wavefront
              readOnly: true
            {{- with $v.extraVolumeMounts }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
      {{- end }}
      containers:
        - name: {{ .component }}
          image: {{ $image | quote }}
          imagePullPolicy: {{ $v.image.pullPolicy }}
          {{- with .command }}
          command:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          {{- with .workingDir }}
          workingDir: {{ . }}
          {{- end }}
          env:
            {{- $env | nindent 12 }}
          {{- with $envFrom }}
          envFrom:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
          {{- if .port }}
          ports:
            - name: http
              containerPort: {{ .port }}
          startupProbe:
            httpGet:
              path: {{ .probePath }}
              port: http
            periodSeconds: 5
            timeoutSeconds: 5
            # Up to 10 minutes: the inference app downloads its models first.
            failureThreshold: 120
          livenessProbe:
            httpGet:
              path: {{ .probePath }}
              port: http
            periodSeconds: 30
            timeoutSeconds: 10
            failureThreshold: 5
          readinessProbe:
            httpGet:
              path: {{ .probePath }}
              port: http
            periodSeconds: 10
            timeoutSeconds: 5
          {{- end }}
          resources:
            {{- toYaml $v.resources | nindent 12 }}
          {{- if or .shm $v.extraVolumeMounts }}
          volumeMounts:
            {{- if .shm }}
            - name: shm
              mountPath: /dev/shm
            {{- end }}
            {{- with $v.extraVolumeMounts }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
          {{- end }}
      {{- if or .shm .dbInit $v.extraVolumes }}
      volumes:
        {{- if .shm }}
        - name: shm
          emptyDir:
            medium: Memory
            sizeLimit: 512Mi
        {{- end }}
        {{- if .dbInit }}
        - name: db-init
          configMap:
            name: {{ include "wavefront.fullname" $root }}-db-init
        {{- end }}
        {{- with $v.extraVolumes }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      {{- end }}
      {{- with (include "wavefront.nodeSelector" (dict "root" $root "values" $v) | fromYaml) }}
      nodeSelector:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with (default $root.Values.tolerations $v.tolerations) }}
      tolerations:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      {{- with (default $root.Values.affinity $v.affinity) }}
      affinity:
        {{- toYaml . | nindent 8 }}
      {{- end }}
{{- if .port }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ $name }}
  labels:
    {{- include "wavefront.labels" $labelArgs | nindent 4 }}
  {{- with $v.service.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  type: {{ $v.service.type }}
  selector:
    {{- include "wavefront.selectorLabels" $labelArgs | nindent 4 }}
  ports:
    - name: http
      port: {{ $v.service.port }}
      targetPort: http
{{- end }}
{{- if $v.autoscaling.enabled }}
---
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ $name }}
  labels:
    {{- include "wavefront.labels" $labelArgs | nindent 4 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ $name }}
  minReplicas: {{ $v.autoscaling.minReplicas }}
  maxReplicas: {{ $v.autoscaling.maxReplicas }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: {{ $v.autoscaling.targetCPUUtilizationPercentage }}
{{- end }}
{{- $minReplicas := ternary $v.autoscaling.minReplicas $v.replicas $v.autoscaling.enabled }}
{{- if and $root.Values.podDisruptionBudget.enabled (gt (int $minReplicas) 1) }}
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ $name }}
  labels:
    {{- include "wavefront.labels" $labelArgs | nindent 4 }}
spec:
  maxUnavailable: 1
  selector:
    matchLabels:
      {{- include "wavefront.selectorLabels" $labelArgs | nindent 6 }}
{{- end }}
{{- end }}

{{/*
uvicorn directly rather than `python server.py`, which turns on the development
file watcher whenever APP_ENV is not "production".
*/}}
{{- define "wavefront.uvicorn" -}}
- /app/.venv/bin/python
- -m
- uvicorn
- server:app
- --host=0.0.0.0
- --port={{ .port }}
- --workers={{ .workers }}
- --log-level=warning
- --forwarded-allow-ips=*
{{- end }}
