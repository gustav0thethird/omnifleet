{{- define "omnifleet.labels" -}}
app.kubernetes.io/name: omnigent
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/part-of: omnifleet
{{- end }}

{{/* Header carrying the caller's identity, as the Omnigent server reads it. */}}
{{- define "omnifleet.authHeader" -}}
{{- .Values.omnigent.auth.header | default "X-Forwarded-Email" -}}
{{- end }}

{{/* Value kept across upgrades: the existing Secret's key if present, else a fresh random string. */}}
{{- define "omnifleet.stable" -}}
{{- $existing := lookup "v1" "Secret" .ns .secret -}}
{{- if and $existing (hasKey $existing.data .key) -}}
{{- index $existing.data .key | b64dec -}}
{{- else -}}
{{- .fallback -}}
{{- end -}}
{{- end }}

{{/* Fail early, with a useful message, when the user has not supplied what the factory cannot run without. */}}
{{- define "omnifleet.validate" -}}
{{- if not .Values.credentials.existingSecret -}}
  {{- if not (or .Values.credentials.anthropic.apiKey .Values.credentials.litellm.apiKey) -}}
    {{- fail "credentials: set credentials.anthropic.apiKey (Anthropic API key) or credentials.litellm.apiKey + credentials.litellm.baseUrl (LiteLLM endpoint), or point credentials.existingSecret at your own Secret" -}}
  {{- end -}}
  {{- if not .Values.credentials.git.token -}}
    {{- fail "credentials: set credentials.git.token (your GitLab/GitHub token for the agents) or credentials.existingSecret" -}}
  {{- end -}}
{{- end -}}
{{- if .Values.board.enabled -}}
  {{- if not (or .Values.board.git.token .Values.board.existingSecret) -}}
    {{- fail "board: set board.git.token (your GitLab/GitHub token for the board) or board.existingSecret" -}}
  {{- end -}}
  {{- if not .Values.board.git.web -}}
    {{- fail "board: set board.git.web, the web URL of your Git server (https://gitlab.com or https://github.com)" -}}
  {{- end -}}
  {{- if not .Values.board.actAs -}}
    {{- fail "board: set board.actAs, the identity (email) the board uses in Omnigent" -}}
  {{- end -}}
  {{- if not (has .Values.board.rootToken.mode (list "generate" "externalSecret" "existing")) -}}
    {{- fail "board: rootToken.mode must be generate, externalSecret or existing" -}}
  {{- end -}}
  {{- if not (has .Values.board.defaultHarness (list "claude" "opencode")) -}}
    {{- fail "board: defaultHarness must be claude or opencode" -}}
  {{- end -}}
  {{- if and (eq .Values.board.defaultHarness "opencode") (not .Values.credentials.existingSecret) (not (and .Values.credentials.litellm.baseUrl .Values.credentials.litellm.apiKey .Values.credentials.litellm.model)) -}}
    {{- fail "board: defaultHarness=opencode needs credentials.litellm.baseUrl, apiKey and model" -}}
  {{- end -}}
{{- end -}}
{{- if and (eq .Values.omnigent.auth.mode "oidc") (not .Values.omnigent.auth.oidc.issuer) -}}
  {{- fail "omnigent.auth.oidc.issuer is required when omnigent.auth.mode=oidc" -}}
{{- end -}}
{{- end }}
