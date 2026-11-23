// Provider marks for the "Connect a model" screen only, where the providers are named.
// Logo geometry from the simple-icons project (https://simpleicons.org), whose icon data
// is released under CC0 1.0: Anthropic, Google Gemini and OpenRouter from v16.38.1, OpenAI
// from v13.21.0 (later releases dropped it). Paths are the originals, uniformly scaled
// onto our 24px grid; the logos remain their owners' trademarks. Providers without an
// openly licensed mark keep a neutral drawing of what they are. Each mark is drawn as
// glass on its own shape (no tile).
import { glassOf } from '../../components/glass/tile'
import type { GlassIcon } from '../../components/glass/types'
import { OWN } from '../../components/glass/own'

const MARKS: Record<string, GlassIcon> = {
  openai: glassOf('M18.786 10.562a3.95 3.95 0 0 0 -0.34 -3.241a3.99 3.99 0 0 0 -4.296 -1.914A4.003 4.003 0 0 0 7.367 6.84a3.95 3.95 0 0 0 -2.638 1.914a3.99 3.99 0 0 0 0.49 4.684a3.947 3.947 0 0 0 0.337 3.241a3.994 3.994 0 0 0 4.3 1.914A3.95 3.95 0 0 0 12.832 19.92a3.997 3.997 0 0 0 3.809 -2.776a3.953 3.953 0 0 0 2.638 -1.914a3.997 3.997 0 0 0 -0.493 -4.668Zm-5.955 8.321a2.954 2.954 0 0 1 -1.898 -0.687l0.094 -0.053l3.154 -1.82a0.525 0.525 0 0 0 0.259 -0.45v-4.446l1.333 0.771a0.047 0.047 0 0 1 0.025 0.034v3.685a2.973 2.973 0 0 1 -2.966 2.966Zm-6.376 -2.723a2.951 2.951 0 0 1 -0.353 -1.989l0.094 0.056l3.157 1.82a0.509 0.509 0 0 0 0.515 0l3.856 -2.223v1.539a0.053 0.053 0 0 1 -0.022 0.041L10.508 17.247a2.969 2.969 0 0 1 -4.053 -1.087ZM5.625 9.291a2.96 2.96 0 0 1 1.561 -1.302V11.736a0.506 0.506 0 0 0 0.256 0.446l3.838 2.214l-1.333 0.771a0.05 0.05 0 0 1 -0.047 0l-3.188 -1.839A2.973 2.973 0 0 1 5.625 9.276Zm10.954 2.545L12.729 9.6L14.059 8.832a0.05 0.05 0 0 1 0.047 0l3.188 1.842a2.966 2.966 0 0 1 -0.446 5.349v-3.747a0.521 0.521 0 0 0 -0.269 -0.44Zm1.327 -1.995l-0.094 -0.056l-3.151 -1.836a0.512 0.512 0 0 0 -0.518 0L10.29 10.172V8.632a0.044 0.044 0 0 1 0.019 -0.041l3.188 -1.839a2.969 2.969 0 0 1 4.409 3.076ZM9.562 12.57l-1.333 -0.768a0.053 0.053 0 0 1 -0.025 -0.037V8.089a2.969 2.969 0 0 1 4.868 -2.279l-0.094 0.053L9.825 7.683a0.525 0.525 0 0 0 -0.259 0.45Zm0.724 -1.561l1.717 -0.99l1.721 0.99v1.98l-1.714 0.99l-1.72 -0.99Z', 1.32),
  anthropic: glassOf('M15.501 6.417h-2.423l4.419 11.166H19.92Zm-7.001 0L4.08 17.583h2.471l0.904 -2.345h4.623l0.904 2.345h2.471L11.034 6.417Zm-0.245 6.747l1.512 -3.924l1.512 3.924Z', 1.32),
  google: glassOf('M11.386 16.685Q12 18.086 12 19.68q0 -1.594 0.595 -2.995q0.614 -1.402 1.651 -2.438t2.438 -1.632Q18.086 12 19.68 12q-1.594 0 -2.995 -0.595a7.872 7.872 0 0 1 -2.438 -1.651a7.872 7.872 0 0 1 -1.651 -2.438Q12 5.914 12 4.32q0 1.594 -0.614 2.995q-0.595 1.402 -1.632 2.438a7.872 7.872 0 0 1 -2.438 1.651Q5.914 12 4.32 12q1.594 0 2.995 0.614q1.402 0.595 2.438 1.632t1.632 2.438', 1.32),
  openrouter: glassOf('M15.058 5.5v1.228q-0.364 -0.017 -0.728 -0.02q-0.453 -0.005 -0.906 0.024c-1.235 0.081 -2.575 0.466 -3.935 1.432c-1.863 1.322 -1.748 1.248 -2.65 1.76c-0.253 0.143 -0.859 0.367 -1.398 0.511c-0.538 0.144 -1.122 0.213 -1.121 0.213v2.707s0.492 0.069 1.03 0.213c0.539 0.143 1.145 0.368 1.398 0.511c0.902 0.511 0.786 0.437 2.65 1.76c1.361 0.966 2.701 1.35 3.935 1.431c0.563 0.037 1.098 0.026 1.635 0.003v1.228l4.622 -2.668l-4.622 -2.669v1.393c-0.55 0.024 -1.031 0.042 -1.458 0.013c-0.873 -0.058 -1.547 -0.228 -2.547 -0.938c-1.436 -1.02 -1.834 -1.297 -2.355 -1.605c0.569 -0.332 0.927 -0.58 2.446 -1.658c0.998 -0.71 1.673 -0.881 2.546 -0.938c0.427 -0.028 0.908 -0.011 1.458 0.013v1.393L19.68 8.169Z', 1.32),
  // our own drawing (two crossed bars), not a traced logo
  xai: glassOf('M5.2 5h3.1l10.5 14h-3.1ZM15.9 5h2.9l-4.4 5.6l-1.5 -2ZM9.6 13.4l1.5 2L8.1 19H5.2Z', 1.32),
}

const NEUTRAL: Record<string, GlassIcon> = {
  custom: OWN.plug,
  local: OWN.laptop,
  aggregator: OWN.branch,
  lab: OWN.cloud,
}

/** The provider's own mark when we have one; otherwise a neutral drawing of its kind. */
export const connectMark = (key: string, kind: string): GlassIcon => MARKS[key] ?? NEUTRAL[kind] ?? NEUTRAL.custom
