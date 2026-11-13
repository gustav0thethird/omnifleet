{{/*
Secrets nobody outside the cluster needs, generated once. generatedSecrets=helm: Helm creates them
and keeps them across upgrades with lookup (not available to `helm template`/Argo CD).
generatedSecrets=externalSecret: External Secrets Operator Password generators create them once
in-cluster (refreshInterval "0"), the same way under any deploy tool.
*/}}
{{- define "omnifleet.esoPassword" -}}
apiVersion: generators.external-secrets.io/v1alpha1
kind: Password
metadata:
  name: {{ .name }}-gen
  namespace: {{ .ns }}
  labels: {{- include "omnifleet.labels" .root | nindent 4 }}
spec: { length: {{ .length }}, digits: {{ div .length 4 }}, symbols: 0, noUpper: false, allowRepeat: true }
---
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: {{ .name }}
  namespace: {{ .ns }}
  labels: {{- include "omnifleet.labels" .root | nindent 4 }}
spec:
  refreshInterval: "0"
  target:
    name: {{ .name }}
    creationPolicy: Owner
    template:
      data: {{- toYaml .data | nindent 8 }}
  dataFrom:
    - sourceRef:
        generatorRef: { apiVersion: generators.external-secrets.io/v1alpha1, kind: Password, name: {{ .name }}-gen }
{{- end }}

{{- define "omnifleet.generatedSecrets" -}}
{{- $ns := .Release.Namespace -}}
{{- $eso := eq .Values.generatedSecrets "externalSecret" -}}
{{- if not (has .Values.generatedSecrets (list "helm" "externalSecret")) -}}
{{- fail "generatedSecrets must be helm or externalSecret" -}}
{{- end -}}
{{- if not .Values.postgres.external.enabled }}
{{- if $eso }}
{{ include "omnifleet.esoPassword" (dict "root" . "ns" $ns "name" "omnigent-db" "length" 40 "data" (dict "password" "{{ .password }}" "DATABASE_URL" "postgresql+psycopg://omnigent:{{ .password }}@omnigent-postgres:5432/omnigent")) }}
{{- else }}
{{- $pw := include "omnifleet.stable" (dict "ns" $ns "secret" "omnigent-db" "key" "password" "fallback" (randAlphaNum 40)) }}
# Generated once, kept across upgrades (lookup).
apiVersion: v1
kind: Secret
metadata:
  name: omnigent-db
  namespace: {{ $ns }}
  labels: {{- include "omnifleet.labels" . | nindent 4 }}
type: Opaque
stringData:
  password: {{ $pw | quote }}
  DATABASE_URL: {{ printf "postgresql+psycopg://omnigent:%s@omnigent-postgres:5432/omnigent" $pw | quote }}
{{- end }}
---
{{- end }}
{{- if $eso }}
{{ include "omnifleet.esoPassword" (dict "root" . "ns" $ns "name" "omnigent-cookie" "length" 64 "data" (dict "OMNIGENT_ACCOUNTS_COOKIE_SECRET" "{{ .password }}")) }}
---
# Session-signing secret (hex, >= 32 bytes); in oidc mode the board signs its short-lived bearers with it.
{{ include "omnifleet.esoPassword" (dict "root" . "ns" $ns "name" "omnigent-session" "length" 64 "data" (dict "OMNIGENT_OIDC_COOKIE_SECRET" "{{ .password | sha256sum }}")) }}
{{- else }}
{{- $cookie := include "omnifleet.stable" (dict "ns" $ns "secret" "omnigent-cookie" "key" "OMNIGENT_ACCOUNTS_COOKIE_SECRET" "fallback" (randAlphaNum 64)) }}
apiVersion: v1
kind: Secret
metadata:
  name: omnigent-cookie
  namespace: {{ $ns }}
  labels: {{- include "omnifleet.labels" . | nindent 4 }}
type: Opaque
stringData:
  OMNIGENT_ACCOUNTS_COOKIE_SECRET: {{ $cookie | quote }}
---
# Session-signing secret (hex, >= 32 bytes). In oidc mode the board signs its own
# short-lived bearer tokens with it; same namespace, so no cross-namespace grant is needed.
{{- $sess := include "omnifleet.stable" (dict "ns" $ns "secret" "omnigent-session" "key" "OMNIGENT_OIDC_COOKIE_SECRET" "fallback" (randAlphaNum 64 | sha256sum)) }}
apiVersion: v1
kind: Secret
metadata:
  name: omnigent-session
  namespace: {{ $ns }}
  labels: {{- include "omnifleet.labels" . | nindent 4 }}
type: Opaque
stringData:
  OMNIGENT_OIDC_COOKIE_SECRET: {{ $sess | quote }}
{{- end }}
{{- if and .Values.board.enabled (eq .Values.board.rootToken.mode "externalSecret") }}
---
# The board's root token, generated once by ESO (board.rootToken.mode=externalSecret).
{{ include "omnifleet.esoPassword" (dict "root" . "ns" $ns "name" .Values.board.rootToken.secretName "length" 48 "data" (dict "BOARD_ADMIN_TOKEN" "{{ .password }}")) }}
{{- end }}
{{- end }}
