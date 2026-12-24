{{- define "nova.name" -}}
{{- if contains "nova" .Release.Name }}{{ .Release.Name | trunc 50 | trimSuffix "-" }}{{ else }}{{ printf "nova-%s" .Release.Name | trunc 50 | trimSuffix "-" }}{{ end -}}
{{- end }}
{{- define "nova.selector" -}}
app.kubernetes.io/name: nova
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
{{- define "nova.labels" -}}
{{ include "nova.selector" . }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}
{{- define "nova.image" -}}
{{- $repository := required "set image.repository to where you pushed nova-runtime" .Values.image.repository -}}
{{- if .Values.image.digest }}{{ $repository }}@{{ .Values.image.digest }}
{{- else }}{{ $repository }}:{{ required "set image.tag or image.digest" .Values.image.tag }}{{ end -}}
{{- end }}
