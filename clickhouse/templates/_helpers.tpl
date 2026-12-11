{{- define "clickhouse.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
{{- end -}}

{{- define "clickhouse.secretName" -}}
clickhouse-credentials
{{- end -}}

{{/*
Headless Service the operator creates for the ClickHouseCluster named "clickhouse"
*/}}
{{- define "clickhouse.serverHost" -}}
clickhouse-clickhouse-headless
{{- end -}}

{{- define "clickhouse.collectorName" -}}
otel-collector
{{- end -}}
