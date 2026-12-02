import createClient from 'openapi-fetch'
import type { components, paths } from './schema'

export type Problem = components['schemas']['Problem']

/** Same-origin client: Flask serves the app at /app and the API at /api/v1 (the Vite dev server proxies /api). */
export const api = createClient<paths>({ baseUrl: '' })

export class ApiError extends Error {
  readonly status: number
  readonly problem?: Problem

  constructor(status: number, message: string, problem?: Problem) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.problem = problem
  }
}

function isProblem(value: unknown): value is Problem {
  return typeof value === 'object' && value !== null && 'title' in value && 'status' in value
}

/** Await an openapi-fetch call and return its data, or throw an ApiError built from the problem details. */
export async function call<T>(request: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  let result: { data?: T; error?: unknown; response: Response }
  try {
    result = await request
  } catch {
    throw new ApiError(0, 'Cannot reach the dashboard server')
  }
  const { data, error, response } = result
  if (response.ok) return data as T
  if (isProblem(error)) throw new ApiError(response.status, error.title, error)
  if (response.status === 401) throw new ApiError(401, 'Login required - reload the page and sign in')
  throw new ApiError(response.status, `Request failed (HTTP ${response.status})`)
}

/** One readable line for notifications, including every field error the server reported. */
export function describeError(error: unknown): string {
  if (!(error instanceof ApiError)) return error instanceof Error ? error.message : String(error)
  const parts = [error.problem?.detail]
  const fields = error.problem?.errors
  if (fields) parts.push(Object.entries(fields).map(([field, message]) => `${field}: ${message}`).join('; '))
  return parts.filter(Boolean).join(' - ') || error.message
}
