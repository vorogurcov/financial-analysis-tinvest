import type { FieldSpec, ParamMap } from '../types'

export interface FieldChoice {
  value: string
  label: string
}

interface ParamFormProps {
  fields: FieldSpec[]
  values: ParamMap
  onChange: (name: string, value: string | number | boolean) => void
  disabled?: boolean
  /** Optional closed option lists keyed by field name (e.g. ticker). */
  choices?: Record<string, FieldChoice[]>
}

function isVisible(field: FieldSpec, values: ParamMap): boolean {
  if (!field.visible_if) return true
  for (const [name, expected] of Object.entries(field.visible_if)) {
    if (values[name] !== expected) return false
  }
  return true
}

export function ParamForm({ fields, values, onChange, disabled, choices }: ParamFormProps) {
  const visible = fields.filter((field) => isVisible(field, values))
  if (!visible.length) {
    return <p className="muted">У этого эксперимента нет дополнительных параметров.</p>
  }

  return (
    <div className="param-grid">
      {visible.map((field) => {
        const value = values[field.name] ?? field.default
        if (field.type === 'boolean') {
          return (
            <label key={field.name} className="param-field checkbox">
              <input
                type="checkbox"
                checked={Boolean(value)}
                disabled={disabled}
                onChange={(event) => onChange(field.name, event.target.checked)}
              />
              <span>{field.label}</span>
              {field.help && <small className="muted">{field.help}</small>}
            </label>
          )
        }

        const options = choices?.[field.name]
        if (options && options.length) {
          return (
            <label key={field.name} className="param-field">
              <span>{field.label}</span>
              <select
                value={String(value ?? '')}
                disabled={disabled}
                onChange={(event) => onChange(field.name, event.target.value)}
              >
                {options.map((item) => (
                  <option key={item.value} value={item.value}>
                    {item.label}
                  </option>
                ))}
              </select>
              {field.help && <small className="muted">{field.help}</small>}
            </label>
          )
        }

        if (field.type === 'string') {
          const options = field.options ?? []
          if (options.length) {
            return (
              <label key={field.name} className="param-field">
                <span>{field.label}</span>
                <select
                  value={String(value ?? '')}
                  disabled={disabled}
                  onChange={(event) => onChange(field.name, event.target.value)}
                >
                  {options.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
                {field.help && <small className="muted">{field.help}</small>}
              </label>
            )
          }
          return (
            <label key={field.name} className="param-field">
              <span>{field.label}</span>
              <input
                type="text"
                value={String(value ?? '')}
                disabled={disabled}
                onChange={(event) => {
                  const raw = event.target.value
                  onChange(field.name, field.uppercase ? raw.toUpperCase() : raw)
                }}
              />
              {field.help && <small className="muted">{field.help}</small>}
            </label>
          )
        }

        return (
          <label key={field.name} className="param-field">
            <span>{field.label}</span>
            <input
              type="number"
              value={Number(value)}
              disabled={disabled}
              min={field.min ?? undefined}
              max={field.max ?? undefined}
              step={field.step ?? (field.type === 'integer' ? 1 : 'any')}
              onChange={(event) => {
                const raw = event.target.value
                if (raw === '') return
                const parsed = field.type === 'integer' ? Number.parseInt(raw, 10) : Number.parseFloat(raw)
                if (!Number.isNaN(parsed)) onChange(field.name, parsed)
              }}
            />
            {field.help && <small className="muted">{field.help}</small>}
          </label>
        )
      })}
    </div>
  )
}

export function defaultsFromFields(fields: FieldSpec[]): ParamMap {
  const out: ParamMap = {}
  for (const field of fields) {
    out[field.name] = field.default
  }
  return out
}
