const apiBase = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

export type Role = 'dispatcher' | 'hub_inspector' | 'rider' | 'customer'
export type User = { id: string; email: string; full_name: string; role: Role; is_active: boolean; created_at: string }
export type Facility = { id: string; facility_code: string; name: string; facility_type: string; parent_facility_id: string | null; is_active: boolean }
export type Route = { id: string; route_code: string; dark_store_id: string; is_active: boolean; active_polygon?: { type: 'Polygon'; coordinates: number[][][] } | null; active_polygon_version_id?: string | null }
export type Rider = { id: string; user_id: string; name: string; availability: string; capacity: Record<string, number> }
export type Order = { id: string; customer_id: string; delivery_date: string; status: string; is_demo_data: boolean; delivery_task_id?: string; snapshot_revision?: number | null; items: { id: string; product_id: string; quantity: number; quantity_unit?: string; packet_count: number | null }[] }
export type Run = { id: string; route_id: string; distribution_centre_id: string; service_date: string; status: string }
export type PlanStop = { id?: string; stop_id?: string; delivery_task_id: string; delivery_run_id: string; sequence_no: number; snapshot: { order_id?: string; address?: string; latitude?: number; longitude?: number; packet_count?: number; delivery_window?: { start?: string; end?: string } } }
export type Plan = { id: string; distribution_centre_id: string; service_date: string; version_no: number; status: string; evaluation?: { routes?: { route_id: string; customer_count: number; order_count: number; packet_count: number; road_distance_meters: number; travel_time_seconds: number; estimated_completion_duration_seconds: number }[] }; stops: PlanStop[] }
export type ExceptionItem = { id: string; exception_type: string; status: string; summary: string; created_at: string }
export type RecoveryAlternative = { id: string; strategy: string; rider_id: string | null; target_delivery_run_id: string | null; feasible: boolean; added_distance_meters: number; packet_count: number; capacity_after_assignment: number; estimated_completion_seconds: number; details: Record<string, unknown> }
export type RecoveryProposal = { id: string; delivery_run_id: string; active_plan_version_id: string; absent_rider_id: string; status: string; alternatives: RecoveryAlternative[] }
export type Position = { rider_id: string; rider_name: string; delivery_run_id: string | null; latitude: number; longitude: number; accuracy_meters: number | null; recorded_at: string; received_at: string; source: string | null }
export type RiderTask = { delivery_task_id: string; order_id: string; status: string; delivery_instructions: string | null; is_demo_data: boolean; delivery_run_id: string; plan_version_id: string; plan_stop_id: string; address: string; items: { order_item_id: string; product_name: string; quantity: number; quantity_unit: string; packet_count: number }[] }
export type Assignment = { assignment_id: string; delivery_run_id: string; service_date: string; plan_version_id: string; route_id: string; stops: PlanStop[] }
export type Tracking = { order_id: string; delivery_task_id: string; status: string; is_demo_data?: boolean; rider_name: string | null; latitude: number | null; longitude: number | null; position_recorded_at: string | null; position_received_at: string | null; gps_stale: boolean | null; eta: string | null }
export type Overview = { service_date: string; orders: { total: number; delivered: number; exceptions: number }; runs: { id: string; route_id: string; status: string }[]; riders: Rider[]; dark_stores: { id: string; name: string; facility_code: string }[]; open_exceptions: ExceptionItem[] }

async function request<T>(path: string, token?: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${apiBase}/api/v1${path}`, {
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...init.headers,
    },
  })
  if (!response.ok) {
    if (response.status === 401 && token) {
      window.dispatchEvent(new Event('optrroute:session-expired'))
    }
    let detail = `Request failed (${response.status})`
    try {
      const body = await response.json() as { detail?: string }
      if (body.detail) detail = body.detail
    } catch { /* response body may be empty */ }
    throw new Error(detail)
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}

export async function login(email: string, password: string) {
  return request<{ access_token: string; token_type: 'bearer'; expires_in: number }>('/auth/token', undefined, {
    method: 'POST', body: JSON.stringify({ email, password }),
  })
}
export const currentUser = (token: string) => request<User>('/auth/me', token)
export async function checkApi() { try { return (await request<{ status: string }>('/health')).status === 'ok' } catch { return false } }
export const getOverview = (token: string, date: string) => request<Overview>(`/dispatcher/overview?service_date=${date}`, token)
export const getOrders = (token: string, date: string) => request<Order[]>(`/orders?service_date=${date}`, token)
export const getRoutes = (token: string) => request<Route[]>('/permanent-routes', token)
export const getRiders = (token: string) => request<Rider[]>('/riders', token)
export const getFacilities = (token: string) => request<Facility[]>('/facilities', token)
export const getRuns = (token: string, date: string) => request<Run[]>(`/delivery-runs?service_date=${date}`, token)
export const getPlans = (token: string, date: string) => request<Plan[]>(`/plans?service_date=${date}`, token)
export const getPositions = (token: string) => request<Position[]>('/dispatcher/positions', token)
export const getExceptions = (token: string) => request<ExceptionItem[]>('/exceptions?status=open', token)
export const getRecoveryProposals = (token: string) => request<RecoveryProposal[]>('/recovery-proposals?status=pending_review', token)
export const getAssignments = (token: string) => request<Assignment[]>('/rider/assignments', token)
export const getRiderTask = (token: string, taskId: string) => request<RiderTask>(`/rider/tasks/${taskId}`, token)
export const getTracking = (token: string, orderId: string) => request<Tracking>(`/customer/orders/${encodeURIComponent(orderId)}/tracking`, token)
export const finalizeOrders = (token: string, date: string, idempotencyKey: string) => request<{ id: string; revision_no: number; snapshot_count: number }>('/orders/finalize', token, {
  method: 'POST', body: JSON.stringify({ service_date: date, source_system: 'dispatcher-web', idempotency_key: idempotencyKey }),
})
export const optimizePlan = (token: string, dc: string, date: string, capacity: number | undefined, idempotencyKey: string) => request<{ plan_version_id: string; version_no: number; status: string; routes: { route_id: string; delivery_run_id: string; task_count: number; packet_count: number; road_distance_meters: number; travel_time_seconds: number }[] }>('/plans/optimize', token, {
  method: 'POST', body: JSON.stringify({ distribution_centre_id: dc, service_date: date, source_system: 'dispatcher-web', idempotency_key: idempotencyKey, packet_capacity: capacity }),
})
export const approvePlan = (token: string, planId: string, idempotencyKey: string) => request<{ plan_version_id: string; action: string; idempotent_replay: boolean }>(`/plans/${planId}/approve`, token, {
  method: 'POST', body: JSON.stringify({ idempotency_key: idempotencyKey }),
})
export const assignRider = (token: string, planId: string, runId: string, riderId: string, key: string) => request<{ id: string }>(`/plans/${planId}/assignments?delivery_run_id=${encodeURIComponent(runId)}&rider_id=${encodeURIComponent(riderId)}&idempotency_key=${encodeURIComponent(key)}`, token, { method: 'POST' })
export const sendGps = (token: string, runId: string, value: { latitude: number; longitude: number; accuracy_meters: number | null; recorded_at: string; device_id: string; device_event_id: string; delivery_run_id: string }) => request<{ id: string; duplicate: boolean }>(`/rider/runs/${runId}/gps`, token, { method: 'POST', body: JSON.stringify(value) })
export const confirmDelivery = (token: string, taskId: string, value: { idempotency_key: string; occurred_at: string; note?: string; delivered_items: { order_item_id: string; delivered_quantity: number; delivered_packet_count: number }[] }) => request<{ event_id: string; idempotent_replay: boolean }>(`/rider/tasks/${taskId}/confirm`, token, { method: 'POST', body: JSON.stringify(value) })
export const reportDeliveryFailure = (token: string, taskId: string, value: { idempotency_key: string; occurred_at: string; reason: string; note?: string }) => request<{ event_id: string; exception_id: string; idempotent_replay: boolean }>(`/rider/tasks/${taskId}/fail`, token, { method: 'POST', body: JSON.stringify(value) })
export const decideRecovery = (token: string, proposalId: string, value: { decision: 'approved' | 'rejected'; alternative_id?: string; idempotency_key: string; reason?: string }) => request<{ proposal_id: string; decision: string; idempotent_replay: boolean }>(`/recovery-proposals/${proposalId}/decision`, token, { method: 'POST', body: JSON.stringify(value) })
export const createProofReference = (token: string, taskId: string, value: { idempotency_key: string; proof_type: string; storage_reference: string; content_hash: string; captured_at: string }) => request<{ id: string; idempotent_replay: boolean }>(`/rider/tasks/${taskId}/proof`, token, { method: 'POST', body: JSON.stringify(value) })
