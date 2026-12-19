import { FormEvent, ReactNode, useCallback, useEffect, useMemo, useState } from 'react'
import { Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { CircleMarker, MapContainer, Polygon, Popup, TileLayer } from 'react-leaflet'
import type { LatLngExpression } from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { useOperationalEvents } from './realtime'
import {
  approvePlan, assignRider, Assignment, checkApi, confirmDelivery, createProofReference,
  currentUser, decideRecovery, ExceptionItem, Facility, finalizeOrders, getAssignments, getExceptions,
  getFacilities, getOrders, getOverview, getPlans, getPositions, getRiderTask, getRiders, getRoutes,
  getRecoveryProposals, getTracking, login, optimizePlan, Order, Plan, Position, RecoveryProposal, reportDeliveryFailure, Rider, RiderTask, Role, Route as PermanentRouteRecord, sendGps, Tracking, User,
} from './api'

const roleNames: Record<Role, string> = {
  dispatcher: 'Dispatcher Dashboard',
  hub_inspector: 'Hub Inspector',
  rider: 'Rider Delivery App',
  customer: 'Customer Tracking',
}
const apiBase = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'
function todayString() {
  const now = new Date()
  return now.getFullYear() + '-' + String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0')
}
function errorMessage(error: unknown) { return error instanceof Error ? error.message : 'The request could not be completed.' }
function formatTime(value: string | null | undefined) { return value ? new Date(value).toLocaleString() : 'Not available' }
function labelStatus(value: string) { return value.replace(/_/g, ' ') }

function SignIn({ onSignedIn }: { onSignedIn: (user: User, token: string) => void }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: FormEvent) {
    event.preventDefault(); setError(''); setBusy(true)
    try {
      const result = await login(email, password)
      onSignedIn(await currentUser(result.access_token), result.access_token)
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }
  return <main className="signin-wrap"><section className="signin-card">
    <div className="brand-mark">SF</div><p className="eyebrow">SID'S FARM · DELIVERY OPERATIONS</p>
    <h1>Welcome to OpttRoute</h1><p className="muted">Sign in with an account provisioned by your dispatcher.</p>
    <form onSubmit={submit} className="form-stack">
      <label>Email address<input autoComplete="username" type="email" required value={email} onChange={e => setEmail(e.target.value)} /></label>
      <label>Password<input autoComplete="current-password" type="password" required value={password} onChange={e => setPassword(e.target.value)} /></label>
      {error && <p role="alert" className="error">{error}</p>}
      <button disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
    <p className="footnote">All three workspaces use the same authenticated operations API.</p>
  </section></main>
}

function PageHeader({ title, subtitle, date, setDate }: { title: string; subtitle: string; date?: string; setDate?: (value: string) => void }) {
  return <div className="page-heading"><div><p className="eyebrow">DELIVERY OPERATIONS</p><h1>{title}</h1><p className="muted">{subtitle}</p></div>
    {date && setDate && <label className="date-picker">Service date<input type="date" value={date} onChange={e => setDate(e.target.value)} /></label>}
  </div>
}
function Notice({ children, tone = 'info' }: { children: ReactNode; tone?: 'info' | 'warning' | 'success' }) {
  return <div className={'notice ' + tone}><span className="notice-icon">{tone === 'success' ? '✓' : 'i'}</span><div>{children}</div></div>
}
function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return <Notice tone="warning"><strong>Could not load this view</strong><p>{message}</p>{onRetry && <button className="button-secondary compact" onClick={onRetry}>Retry</button>}</Notice>
}
function Stat({ label, value, detail }: { label: string; value: string | number; detail?: string }) {
  return <article className="stat-card"><span>{label}</span><strong>{value}</strong>{detail && <small>{detail}</small>}</article>
}
function Empty({ title, detail }: { title: string; detail: string }) {
  return <div className="empty-state"><span className="empty-mark">—</span><strong>{title}</strong><p>{detail}</p></div>
}

function PositionMap({ positions, routes = [] }: { positions: Position[]; routes?: PermanentRouteRecord[] }) {
  const routePolygons = routes.filter(route => route.active_polygon?.coordinates?.[0]?.length)
  const center = useMemo(() => {
    const points: [number, number][] = positions.map(item => [item.latitude, item.longitude])
    routes.forEach(route => route.active_polygon?.coordinates?.[0]?.forEach(point => points.push([point[1], point[0]])))
    if (!points.length) return null
    return [points.reduce((sum, point) => sum + point[0], 0) / points.length,
      points.reduce((sum, point) => sum + point[1], 0) / points.length] as [number, number]
  }, [positions, routes])
  if (!center) return <Empty title="No saved route area or rider GPS" detail="Saved service polygons and actual rider device positions appear here when available." />
  return <div className="map-frame"><MapContainer center={center} zoom={13} scrollWheelZoom={false}>
    <TileLayer attribution="&copy; OpenStreetMap contributors" url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
    {routePolygons.map(route => <Polygon key={route.id + (route.active_polygon_version_id ?? '')}
      positions={route.active_polygon!.coordinates.map(ring => ring.map(point => [point[1], point[0]] as LatLngExpression))}
      pathOptions={{ color: '#59794e', fillColor: '#91ad7d', fillOpacity: .18, weight: 2 }}>
      <Popup><strong>{route.route_code}</strong><br />Saved route service area · polygon {route.active_polygon_version_id?.slice(0, 8)}</Popup>
    </Polygon>)}
    {positions.map(position => <CircleMarker key={position.rider_id + position.recorded_at} center={[position.latitude, position.longitude]} radius={9} pathOptions={{ color: '#fff', weight: 3, fillColor: '#2d6d45', fillOpacity: .95 }}>
      <Popup><strong>{position.rider_name}</strong><br />Actual device position<br />Recorded {formatTime(position.recorded_at)}</Popup>
  </CircleMarker>)}
  </MapContainer><p className="map-caption">Shaded areas are saved permanent-route polygons. Dots are actual received rider GPS only; no road paths are inferred.</p></div>
}

function DispatcherWorkspace({ token, role }: { token: string; role: 'dispatcher' | 'hub_inspector' }) {
  const [date, setDate] = useState(todayString())
  const [overview, setOverview] = useState<any>(null)
  const [orders, setOrders] = useState<Order[]>([])
  const [routes, setRoutes] = useState<PermanentRouteRecord[]>([])
  const [riders, setRiders] = useState<Rider[]>([])
  const [facilities, setFacilities] = useState<Facility[]>([])
  const [plans, setPlans] = useState<Plan[]>([])
  const [positions, setPositions] = useState<Position[]>([])
  const [exceptions, setExceptions] = useState<ExceptionItem[]>([])
  const [recoveryProposals, setRecoveryProposals] = useState<RecoveryProposal[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [selectedDc, setSelectedDc] = useState('')
  const [capacity, setCapacity] = useState('100')
  const [message, setMessage] = useState('')
  const [riderChoice, setRiderChoice] = useState<Record<string, string>>({})
  const [manifestLines, setManifestLines] = useState<Record<string, any[]>>({})
  const load = useCallback(async () => {
    setError('')
    try {
      const [summary, orderRows, routeRows, riderRows, facilityRows, planRows, gpsRows, exceptionRows, recoveryRows] = await Promise.all([
        getOverview(token, date), getOrders(token, date), getRoutes(token), getRiders(token), getFacilities(token),
        getPlans(token, date), getPositions(token), getExceptions(token), getRecoveryProposals(token),
      ])
      setOverview(summary); setOrders(orderRows); setRoutes(routeRows); setRiders(riderRows)
      const centres = facilityRows.filter(item => item.facility_type === 'distribution_centre')
      setFacilities(centres); setPlans(planRows); setPositions(gpsRows); setExceptions(exceptionRows)
      setRecoveryProposals(recoveryRows)
      if (!selectedDc && centres.length) setSelectedDc(centres[0].id)
    } catch (reason) { setError(errorMessage(reason)) }
  }, [token, date])
  useEffect(() => { void load() }, [load])
  const socket = useOperationalEvents(token, '[{}]', event => {
    setMessage('Live update: ' + event.type.replace(/\./g, ' '))
  }, () => { void load() })
  async function act(action: () => Promise<unknown>, success: string) {
    setBusy(true); setMessage(''); setError('')
    try { await action(); setMessage(success); await load() } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }
  async function finalize() {
    await act(() => finalizeOrders(token, date, 'finalize:' + date), 'Daily orders finalized as an immutable snapshot revision.')
  }
  async function planRoutes() {
    if (!selectedDc) { setError('Create or select a distribution centre before route planning.'); return }
    setBusy(true); setError(''); setMessage('')
    try {
      const result = await optimizePlan(token, selectedDc, date, capacity ? Number(capacity) : undefined, 'plan:' + selectedDc + ':' + date + ':' + Date.now())
      setMessage('Plan v' + result.version_no + ' proposed across ' + result.routes.length + ' permanent routes.')
      await load()
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }
  async function approve(plan: Plan) {
    await act(() => approvePlan(token, plan.id, 'approve:' + plan.id), 'Plan v' + plan.version_no + ' is active.')
  }
  async function assign(plan: Plan, runId: string) {
    const rider = riderChoice[runId]
    if (!rider) { setError('Select an available rider first.'); return }
    await act(() => assignRider(token, plan.id, runId, rider, 'assign:' + plan.id + ':' + runId + ':' + rider), 'Rider assignment saved.')
  }
  async function postJson(path: string, body?: unknown) {
    const response = await fetch(apiBase + '/api/v1' + path, { method: 'POST',
      headers: { Authorization: 'Bearer ' + token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}) })
    const result = await response.json()
    if (!response.ok) throw new Error(result.detail ?? 'Request failed')
    return result
  }
  async function createManifest(plan: Plan, runId: string) {
    setBusy(true); setError('')
    try {
      const response = await postJson('/plans/' + plan.id + '/runs/' + runId + '/manifest')
      setManifestLines(prev => ({ ...prev, [runId]: response.lines ?? [] }))
      setMessage('Packet manifest calculated from the approved finalized plan.')
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }
  async function pickupManifest(plan: Plan, runId: string) {
    setBusy(true); setError('')
    try {
      const manifests = await fetch(apiBase + '/api/v1/plans/' + plan.id + '/manifests', { headers: { Authorization: 'Bearer ' + token } })
      const list = await manifests.json()
      const manifest = list.find((row: any) => row.delivery_run_id === runId)
      if (!manifest) throw new Error('Create the packet manifest first.')
      const picked_packet_counts = Object.fromEntries(manifest.lines.map((line: any) => [line.product_id, line.planned_packet_count]))
      await postJson('/packet-manifests/' + manifest.id + '/pickup', { picked_packet_counts })
      setMessage('Manifest pickup confirmed from the planned packet quantities.')
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }
  async function proposeRecovery(runId: string) {
    setBusy(true); setError(''); setMessage('')
    try {
      const proposal = await postJson('/delivery-runs/' + runId + '/recovery-proposals', {
        source_system: 'dispatcher-web', idempotency_key: 'absence:' + runId + ':' + Date.now(),
        absence_reason: 'Rider reported unavailable; review replacement options.' }) as RecoveryProposal
      setMessage('Recovery options evaluated. Review the alternatives before approving.')
      await load()
      if (proposal.status === 'pending_review') setRecoveryProposals(current => current.some(item => item.id === proposal.id) ? current : [proposal, ...current])
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }
  async function reviewRecovery(proposal: RecoveryProposal, decision: 'approved' | 'rejected', alternativeId?: string) {
    setBusy(true); setError(''); setMessage('')
    try {
      await decideRecovery(token, proposal.id, { decision, alternative_id: alternativeId,
        idempotency_key: decision + ':' + proposal.id + ':' + (alternativeId ?? 'none') })
      setMessage(decision === 'approved' ? 'Recovery plan approved and committed.' : 'Recovery proposal rejected.')
      await load()
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }

  const summary = overview?.orders ?? { total: orders.length, delivered: orders.filter(item => item.status === 'delivered').length, exceptions: orders.filter(item => item.status === 'exception').length }
  const availableRiders = riders.filter(rider => rider.availability === 'available')
  const latestPositions = useMemo(() => {
    const latest = new Map<string, Position>()
    positions.forEach(position => {
      const key = position.rider_id + ':' + (position.delivery_run_id ?? '')
      const previous = latest.get(key)
      if (!previous || Date.parse(position.recorded_at) > Date.parse(previous.recorded_at)) latest.set(key, position)
    })
    return Array.from(latest.values())
  }, [positions])
  return <>
    <PageHeader title={roleNames[role]} subtitle={role === 'dispatcher' ? 'Daily orders, road-based planning, rider assignments and exceptions.' : 'Review dispatch readiness and packet manifests.'} date={date} setDate={setDate} />
    {error && <ErrorNotice message={error} onRetry={() => void load()} />}
    {message && <Notice tone="success"><strong>Saved</strong><p>{message}</p></Notice>}
    <section className="stat-grid">
      <Stat label="Daily orders" value={summary.total} detail={orders.filter(order => order.is_demo_data).length + ' labelled demo'} />
      <Stat label="Delivered" value={summary.delivered} detail="Recorded delivery events" />
      <Stat label="Delivery runs" value={overview?.runs.length ?? 0} detail="Permanent route executions" />
      <Stat label="Open exceptions" value={overview?.open_exceptions.length ?? exceptions.length} detail="Requires dispatcher review" />
    </section>
    <div className="content-grid dispatcher-grid">
      <section className="panel panel-wide"><div className="panel-title"><div><p className="eyebrow">LIVE OPERATIONS</p><h2>Rider positions</h2></div><div className="panel-badges"><span className="socket-pill"><i className={socket.connected ? 'socket-on' : ''} />{socket.connected ? 'Live updates connected' : socket.retrying ? 'Reconnecting live updates' : 'Connecting live updates'}</span><span className="live-pill"><i /> Actual GPS only</span></div></div>
        <PositionMap positions={latestPositions} routes={routes} />
        {latestPositions.length > 0 && <div className="position-list">{latestPositions.slice(0, 5).map(item => <div className="position-row" key={item.rider_id + item.recorded_at}><span className="avatar">{item.rider_name.slice(0, 1)}</span><div><strong>{item.rider_name}</strong><small>{item.source ?? 'device input'} · recorded {formatTime(item.recorded_at)}</small></div><span className="coord">{item.latitude.toFixed(4)}, {item.longitude.toFixed(4)}</span></div>)}</div>}
      </section>
      <section className="panel"><div className="panel-title"><div><p className="eyebrow">PLANNING</p><h2>Prepare today's plan</h2></div></div>
        <p className="muted">Finalization snapshots subscriptions and orders. Optimization uses configured road distances, packet capacity and delivery windows.</p>
        <div className="form-stack compact-stack">
          <label>Distribution centre<select value={selectedDc} onChange={e => setSelectedDc(e.target.value)}><option value="">Select centre</option>{facilities.map(item => <option key={item.id} value={item.id}>{item.name} · {item.facility_code}</option>)}</select></label>
          <label>Packet capacity<input type="number" min="1" value={capacity} onChange={e => setCapacity(e.target.value)} /></label>
          <button disabled={busy} onClick={() => void finalize()}>{busy ? 'Working…' : 'Finalize daily orders'}</button>
          <button className="button-secondary" disabled={busy || !selectedDc} onClick={() => void planRoutes()}>Optimize routes</button>
        </div>
        <p className="fine-print">Requires actual customer and configured depot coordinates plus a road-distance provider. No straight-line fallback.</p>
      </section>
      <section className="panel"><div className="panel-title"><div><p className="eyebrow">NETWORK</p><h2>Routes & dark stores</h2></div></div>
        {overview?.dark_stores?.length ? overview.dark_stores.map((store: { id: string; name: string; facility_code: string }) => <div className="network-item" key={store.id}><strong>{store.name}</strong><small>{store.facility_code}</small>{routes.filter(route => route.dark_store_id === store.id).map(route => <span key={route.id}>Route {route.route_code}</span>)}</div>) : <Empty title="No dark stores configured" detail="Add a plant, distribution centre, dark store and permanent route to begin planning." />}
        <p className="fine-print">Permanent route geometry is managed by polygon version. The map shows GPS points only until route geometry is available to the map API.</p>
      </section>
      <section className="panel panel-wide"><div className="panel-title"><div><p className="eyebrow">DELIVERY WORK</p><h2>Orders</h2></div><span className="count-tag">{orders.length}</span></div>
        {orders.length ? <div className="table-wrap"><table><thead><tr><th>Customer</th><th>Order</th><th>Items</th><th>Status</th><th>Data</th></tr></thead><tbody>{orders.map(order => <tr key={order.id}><td>{order.customer_id.slice(0, 8)}</td><td className="mono">{order.id.slice(0, 8)}</td><td>{order.items.reduce((sum, item) => sum + (item.packet_count ?? 0), 0)} packets</td><td><span className={'status-chip ' + order.status}>{labelStatus(order.status)}</span></td><td>{order.is_demo_data ? <span className="demo-badge">DEMO ONLY</span> : 'Operational'}</td></tr>)}</tbody></table></div> : <Empty title="No orders for this service date" detail="Orders appear here after entry or subscription finalization." />}
      </section>
      <section className="panel panel-wide"><div className="panel-title"><div><p className="eyebrow">PLAN VERSIONS</p><h2>Route review</h2></div><span className="count-tag">{plans.length}</span></div>
        {!plans.length ? <Empty title="No route plans yet" detail="Finalize orders and run road-based optimization to propose a plan." /> : plans.map(plan => <article className="plan-card" key={plan.id}>
          <div className="plan-card-head"><div><strong>Plan v{plan.version_no}</strong><small>{plan.service_date} · {plan.stops.length} ordered stops</small></div><span className={'status-chip ' + plan.status}>{labelStatus(plan.status)}</span></div>
          {!!plan.evaluation?.routes?.length && <div className="route-metrics">{plan.evaluation.routes.map(route => <div key={route.route_id}><strong>{route.customer_count} stops · {route.packet_count} packets</strong><span>{(route.road_distance_meters / 1000).toFixed(1)} road km · {Math.round(route.travel_time_seconds / 60)} min travel · {Math.round(route.estimated_completion_duration_seconds / 60)} min estimated completion</span></div>)}</div>}
          {role === 'dispatcher' && plan.status === 'proposed' && <button className="button-secondary compact" onClick={() => void approve(plan)} disabled={busy}>Review and approve</button>}
          <div className="route-run-list">{Array.from(new Set(plan.stops.map(stop => stop.delivery_run_id))).map(runId => {
            const stopCount = plan.stops.filter(stop => stop.delivery_run_id === runId).length
            return <div className="route-run-row" key={runId}><div><strong>Run · {runId.slice(0, 8)}</strong><small>{stopCount} stops</small></div>
              {role === 'dispatcher' && plan.status === 'approved' && <div className="inline-actions"><select aria-label="Select available rider" value={riderChoice[runId] ?? ''} onChange={event => setRiderChoice(current => ({ ...current, [runId]: event.target.value }))}><option value="">Choose rider</option>{availableRiders.map(rider => <option key={rider.id} value={rider.id}>{rider.name}</option>)}</select><button className="button-secondary compact" onClick={() => void assign(plan, runId)}>Assign</button></div>}
              {role === 'hub_inspector' && plan.status === 'approved' && <div className="inline-actions"><button className="button-secondary compact" onClick={() => void createManifest(plan, runId)} disabled={busy}>Build manifest</button><button className="button-secondary compact" onClick={() => void pickupManifest(plan, runId)} disabled={busy}>Confirm pickup</button></div>}
              {role === 'dispatcher' && plan.status === 'approved' && !recoveryProposals.some(proposal => proposal.delivery_run_id === runId) && <button className="button-secondary compact" disabled={busy} onClick={() => void proposeRecovery(runId)}>Report rider absent / evaluate recovery</button>}
            </div>
          })}</div>
          {Object.entries(manifestLines).map(([runId, lines]) => plan.stops.some(stop => stop.delivery_run_id === runId) && <div className="manifest-summary" key={runId}><strong>Packet manifest</strong>{lines.map((line: any) => <span key={line.product_id}>{line.planned_packet_count} packets · {line.quantity_unit}</span>)}</div>)}
        </article>)}
      </section>
      {role === 'dispatcher' && <section className="panel panel-wide"><div className="panel-title"><div><p className="eyebrow">RIDER ABSENCE</p><h2>Recovery review</h2></div><span className="count-tag">{recoveryProposals.length}</span></div>
        {recoveryProposals.length ? <div className="stack-list">{recoveryProposals.map(proposal => <article className="plan-card" key={proposal.id}><strong>Run {proposal.delivery_run_id.slice(0, 8)} · {proposal.alternatives.length} alternatives</strong>
          {proposal.alternatives.map(alternative => <div className="route-run-row" key={alternative.id}><div><strong>{alternative.strategy.replace(/_/g, ' ')}</strong><small>{(alternative.added_distance_meters / 1000).toFixed(1)} added km · {alternative.packet_count} packets · capacity impact {alternative.capacity_after_assignment} · {Math.round(alternative.estimated_completion_seconds / 60)} min completion</small></div>
            {alternative.feasible && <button className="button-secondary compact" disabled={busy} onClick={() => void reviewRecovery(proposal, 'approved', alternative.id)}>Approve this option</button>}</div>)}
          <button className="button-danger compact" disabled={busy} onClick={() => void reviewRecovery(proposal, 'rejected')}>Reject proposal</button>
        </article>)}</div> : <Empty title="No recovery proposals awaiting review" detail="Use the run action above when a rider reports an absence." />}
      </section>}
      <section className="panel"><div className="panel-title"><div><p className="eyebrow">EXCEPTIONS</p><h2>Needs attention</h2></div><span className="count-tag">{exceptions.length}</span></div>
        {exceptions.length ? <div className="stack-list">{exceptions.map(item => <div className="exception-row" key={item.id}><span className="exception-mark">!</span><div><strong>{item.exception_type.replace(/_/g, ' ')}</strong><p>{item.summary}</p><small>{formatTime(item.created_at)}</small></div></div>)}</div> : <Empty title="No open exceptions" detail="Exceptions appear when they are reported through operations." />}
      </section>
    </div>
  </>
}

function RiderWorkspace({ token }: { token: string }) {
  const [assignments, setAssignments] = useState<Assignment[]>([])
  const [tasks, setTasks] = useState<Record<string, RiderTask>>({})
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [gpsOn, setGpsOn] = useState(false)
  const [gpsStatus, setGpsStatus] = useState('Location sharing is off')
  const [watchId, setWatchId] = useState<number | null>(null)
  const [busyTask, setBusyTask] = useState('')
  const [proofFiles, setProofFiles] = useState<Record<string, File | undefined>>({})
  const [proofTypes, setProofTypes] = useState<Record<string, string>>({})
  const [failureReasons, setFailureReasons] = useState<Record<string, string>>({})
  const [failureNotes, setFailureNotes] = useState<Record<string, string>>({})
  const [failureKeys, setFailureKeys] = useState<Record<string, string>>({})
  const [externalProofRefs, setExternalProofRefs] = useState<Record<string, string>>({})
  const [externalProofHashes, setExternalProofHashes] = useState<Record<string, string>>({})
  const load = useCallback(async () => {
    setError('')
    try {
      const rows = await getAssignments(token); setAssignments(rows)
      const taskRows = await Promise.all(rows.flatMap(row => row.stops.map(stop => getRiderTask(token, stop.delivery_task_id).catch(() => null))))
      setTasks(Object.fromEntries(taskRows.filter((item): item is RiderTask => item !== null).map(item => [item.delivery_task_id, item])))
    } catch (reason) { setError(errorMessage(reason)) }
  }, [token])
  useEffect(() => { void load() }, [load])
  const riderScopeKey = JSON.stringify(assignments.map(row => ({ delivery_run_id: row.delivery_run_id })))
  const socket = useOperationalEvents(token, riderScopeKey, event => {
    setMessage('Run update: ' + event.type.replace(/\./g, ' '))
  }, () => { void load() })
  function startGps(runId: string) {
    if (!navigator.geolocation) { setGpsStatus('This device does not provide browser location.'); return }
    setError('')
    const id = navigator.geolocation.watchPosition(async position => {
      const recordedAt = new Date(position.timestamp).toISOString()
      setGpsStatus('Sending actual device location')
      try {
        let deviceId = localStorage.getItem('optrroute-device-id')
        if (!deviceId) { deviceId = crypto.randomUUID(); localStorage.setItem('optrroute-device-id', deviceId) }
        await sendGps(token, runId, { latitude: position.coords.latitude, longitude: position.coords.longitude,
          accuracy_meters: Number.isFinite(position.coords.accuracy) ? position.coords.accuracy : null,
          recorded_at: recordedAt, device_id: deviceId, device_event_id: crypto.randomUUID(), delivery_run_id: runId })
        setGpsStatus('Last device position sent at ' + new Date().toLocaleTimeString())
      } catch (reason) { setError(errorMessage(reason)); setGpsStatus('Could not send location') }
    }, reason => setGpsStatus('Location unavailable: ' + reason.message),
    { enableHighAccuracy: true, maximumAge: 0, timeout: 15000 })
    setWatchId(id); setGpsOn(true)
  }
  function stopGps() { if (watchId !== null) navigator.geolocation?.clearWatch(watchId); setWatchId(null); setGpsOn(false); setGpsStatus('Location sharing is off') }
  async function confirm(taskId: string) {
    const task = tasks[taskId]
    if (!task) { setError('Could not load finalized delivery lines; confirmation is unavailable.'); return }
    setBusyTask(taskId); setError(''); setMessage('')
    try {
      await confirmDelivery(token, taskId, { idempotency_key: 'delivery:' + taskId,
        occurred_at: new Date().toISOString(), delivered_items: task.items.map(item => ({
          order_item_id: item.order_item_id, delivered_quantity: item.quantity, delivered_packet_count: item.packet_count,
        })) })
      setMessage('Delivery recorded with finalized product quantities.'); await load()
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusyTask('') }
  }
  async function reportFailure(taskId: string) {
    const key = failureKeys[taskId] ?? crypto.randomUUID()
    setFailureKeys(current => ({ ...current, [taskId]: key }))
    setBusyTask(taskId); setError(''); setMessage('')
    try {
      await reportDeliveryFailure(token, taskId, { idempotency_key: key, occurred_at: new Date().toISOString(),
        reason: failureReasons[taskId] ?? 'customer_unavailable', note: failureNotes[taskId] || undefined })
      setFailureKeys(current => { const next = { ...current }; delete next[taskId]; return next })
      setMessage('Failed delivery recorded and sent to dispatcher exceptions.')
      await load()
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusyTask('') }
  }
  async function saveProof(taskId: string) {
    const file = proofFiles[taskId]
    if (!file) { setError('Choose a JPEG or PNG proof image first.'); return }
    setBusyTask(taskId); setError('')
    try {
      const idempotencyKey = 'proof:' + taskId + ':' + file.size + ':' + file.lastModified + ':' + file.name.slice(0, 32)
      const response = await fetch(apiBase + '/api/v1/rider/tasks/' + taskId + '/proof-upload', {
        method: 'PUT',
        headers: { Authorization: 'Bearer ' + token, 'Content-Type': file.type,
          'Idempotency-Key': idempotencyKey, 'X-Proof-Type': proofTypes[taskId] ?? 'photo',
          'X-Captured-At': new Date().toISOString() },
        body: file,
      })
      if (response.status === 401) window.dispatchEvent(new Event('optrroute:session-expired'))
      const body = await response.json()
      if (!response.ok) throw new Error(body.detail ?? 'Proof upload failed.')
      setMessage('Proof image uploaded and recorded. Reference: ' + body.storage_reference)
      setProofFiles(current => ({ ...current, [taskId]: undefined }))
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusyTask('') }
  }
  async function saveExternalProof(taskId: string) {
    const reference = externalProofRefs[taskId]?.trim()
    const contentHash = externalProofHashes[taskId]?.trim()
    if (!reference) { setError('Enter the external storage reference.'); return }
    if (!contentHash || !/^[a-fA-F0-9]{64}$/.test(contentHash)) { setError('Enter the actual 64-character SHA-256 hash returned by that storage provider.'); return }
    setBusyTask(taskId); setError('')
    try {
      await createProofReference(token, taskId, { idempotency_key: 'external-proof:' + taskId + ':' + contentHash,
        proof_type: proofTypes[taskId] ?? 'photo', storage_reference: reference, content_hash: contentHash,
        captured_at: new Date().toISOString() })
      setMessage('External proof reference recorded; the file remains with the external storage provider.')
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusyTask('') }
  }
  useEffect(() => () => { if (watchId !== null) navigator.geolocation?.clearWatch(watchId) }, [watchId])
  return <>
    <PageHeader title="Your delivery runs" subtitle="Mobile rider workspace · assigned stops and device-reported location." />
    {error && <ErrorNotice message={error} onRetry={() => void load()} />}
    {message && <Notice tone="success"><strong>Saved</strong><p>{message}</p></Notice>}
    <Notice><strong>GPS is sent only from this device after you start sharing.</strong><p>No simulated positions are displayed or submitted. Keep this page open while sharing is active.</p></Notice>
    <div className="rider-toolbar"><div><span className={'gps-state ' + (gpsOn ? 'gps-on' : '')}><i />{gpsStatus}</span><small>{socket.connected ? 'Live run updates connected' : socket.retrying ? 'Reconnecting to run updates…' : 'Connecting to run updates…'}</small></div>
      {assignments[0] && (gpsOn ? <button className="button-danger" onClick={stopGps}>Stop sharing</button> : <button onClick={() => startGps(assignments[0].delivery_run_id)}>Start GPS sharing</button>)}
    </div>
    {!assignments.length ? <section className="panel"><Empty title="No active rider assignment" detail="Your dispatcher will assign an approved daily plan to your rider profile." /></section> :
      <div className="rider-run-stack">{assignments.map(assignment => <section className="panel rider-run" key={assignment.assignment_id}>
        <div className="panel-title"><div><p className="eyebrow">{assignment.service_date}</p><h2>Assigned route</h2></div><span className="status-chip approved">Run {assignment.delivery_run_id.slice(0, 8)}</span></div>
        <p className="muted">Plan {assignment.plan_version_id.slice(0, 8)}</p>
        <div className="stop-list">{assignment.stops.map((stop, index) => {
          const task = tasks[stop.delivery_task_id]
          return <article className="rider-stop" key={stop.stop_id ?? stop.id ?? stop.delivery_task_id}><span className="stop-number">{index + 1}</span><div className="stop-body">
            <strong>{task?.address ?? stop.snapshot.address ?? 'Delivery address unavailable'}</strong>
            <p>{stop.snapshot.packet_count ?? 0} packets · Window {stop.snapshot.delivery_window?.start ?? '—'}–{stop.snapshot.delivery_window?.end ?? '—'}</p>
            {task?.is_demo_data && <span className="demo-badge">DEMO ONLY</span>}
            {task?.delivery_instructions && <p className="instructions">{task.delivery_instructions}</p>}
            {task?.items.map(item => <div className="product-line" key={item.order_item_id}><span>{item.product_name}</span><strong>{item.quantity} {item.quantity_unit} · {item.packet_count} packets</strong></div>)}
            {stop.snapshot.latitude !== undefined && stop.snapshot.longitude !== undefined && <a className="button-link" href={'https://www.google.com/maps/search/?api=1&query=' + stop.snapshot.latitude + ',' + stop.snapshot.longitude} target="_blank" rel="noreferrer">Open navigation</a>}
            <button className="button-secondary compact" disabled={busyTask === stop.delivery_task_id || !task || task.status === 'completed'} onClick={() => void confirm(stop.delivery_task_id)}>{task?.status === 'completed' ? 'Completed' : 'Confirm delivered'}</button>
            {task?.status !== 'completed' && <details className="external-proof"><summary>Report failed delivery</summary>
              <label className="proof-reference">Reason<select value={failureReasons[stop.delivery_task_id] ?? 'customer_unavailable'} onChange={event => setFailureReasons(current => ({ ...current, [stop.delivery_task_id]: event.target.value }))}><option value="customer_unavailable">Customer unavailable</option><option value="address_issue">Address issue</option><option value="access_issue">Access issue</option><option value="customer_declined">Customer declined</option><option value="other">Other</option></select></label>
              <label className="proof-reference">Details<textarea rows={2} value={failureNotes[stop.delivery_task_id] ?? ''} onChange={event => setFailureNotes(current => ({ ...current, [stop.delivery_task_id]: event.target.value }))} /></label>
              <button className="button-danger compact" disabled={busyTask === stop.delivery_task_id} onClick={() => void reportFailure(stop.delivery_task_id)}>Record failed delivery</button>
            </details>}
            <label className="proof-reference">Delivery proof image (JPEG or PNG)<input type="file" accept="image/jpeg,image/png" onChange={event => setProofFiles(current => ({ ...current, [stop.delivery_task_id]: event.target.files?.[0] }))} /></label>
            <label className="proof-reference">Proof type<select value={proofTypes[stop.delivery_task_id] ?? 'photo'} onChange={event => setProofTypes(current => ({ ...current, [stop.delivery_task_id]: event.target.value }))}><option value="photo">Photo</option><option value="signature">Signature</option><option value="recipient_confirmation">Recipient confirmation</option><option value="other">Other</option></select></label>
            <button className="button-secondary compact" onClick={() => void saveProof(stop.delivery_task_id)} disabled={busyTask === stop.delivery_task_id || !proofFiles[stop.delivery_task_id]}>Upload proof image</button>
            <details className="external-proof"><summary>Use external proof storage</summary>
              <label className="proof-reference">External storage reference<input value={externalProofRefs[stop.delivery_task_id] ?? ''} onChange={event => setExternalProofRefs(current => ({ ...current, [stop.delivery_task_id]: event.target.value }))} placeholder="Provider URI or reference" /></label>
              <label className="proof-reference">Actual SHA-256 from provider<input value={externalProofHashes[stop.delivery_task_id] ?? ''} onChange={event => setExternalProofHashes(current => ({ ...current, [stop.delivery_task_id]: event.target.value }))} placeholder="64 hexadecimal characters" /></label>
              <button className="button-secondary compact" onClick={() => void saveExternalProof(stop.delivery_task_id)} disabled={busyTask === stop.delivery_task_id}>Record external reference</button>
            </details>
          </div></article>
        })}</div>
      </section>)}</div>}
  </>
}

function CustomerWorkspace({ token }: { token: string }) {
  const [orderId, setOrderId] = useState('')
  const [tracking, setTracking] = useState<Tracking | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const refreshTracking = useCallback(async (reference: string) => {
    if (!reference) return
    setBusy(true); setError('')
    try {
      setTracking(await getTracking(token, reference))
    } catch (reason) { setError(errorMessage(reason)) } finally { setBusy(false) }
  }, [token])
  function search(event?: FormEvent) { event?.preventDefault(); void refreshTracking(orderId.trim()) }
  const customerScopeKey = tracking ? JSON.stringify([{ order_id: tracking.order_id }]) : ''
  const socket = useOperationalEvents(token, customerScopeKey, event => {
    setError('');
  }, () => { if (tracking?.order_id) void refreshTracking(tracking.order_id) })
  return <>
    <PageHeader title="Track your delivery" subtitle="Private order progress from the shared delivery system." />
    <section className="panel customer-search"><form className="search-form" onSubmit={search}><label>Order reference<input value={orderId} onChange={event => setOrderId(event.target.value)} placeholder="Enter the order reference from your confirmation" required /></label><button disabled={busy}>{busy ? 'Checking…' : 'Track order'}</button></form>
      <p className="fine-print">Tracking is limited to orders linked to your signed-in customer profile.</p></section>
    {error && <ErrorNotice message={error} />}
    {tracking && <section className="customer-track-grid">
      <article className="panel"><div className="panel-title"><p className="eyebrow">ORDER STATUS</p><span className="socket-pill"><i className={socket.connected ? 'socket-on' : ''} />{socket.connected ? 'Live' : 'Reconnecting'}</span></div>{tracking.is_demo_data && <span className="demo-badge">DEMO ONLY</span>}<div className="customer-status"><span className="status-icon">{tracking.status === 'completed' ? '✓' : '•'}</span><div><h2>{labelStatus(tracking.status)}</h2><p>Order {tracking.order_id.slice(0, 8)}</p></div></div>
        <div className="tracking-details"><div><span>Delivery task</span><strong>{tracking.delivery_task_id.slice(0, 8)}</strong></div><div><span>Assigned rider</span><strong>{tracking.rider_name ?? 'Not assigned'}</strong></div><div><span>ETA</span><strong>{tracking.eta ? formatTime(tracking.eta) : 'Not available'}</strong></div></div>
      </article>
      <article className="panel"><p className="eyebrow">RIDER LOCATION</p><h2>Last reported position</h2>
        {tracking.latitude !== null && tracking.longitude !== null ? <>
          <PositionMap positions={[{ rider_id: tracking.delivery_task_id, rider_name: tracking.rider_name ?? 'Assigned rider', delivery_run_id: null,
            latitude: tracking.latitude, longitude: tracking.longitude, accuracy_meters: null,
            recorded_at: tracking.position_recorded_at ?? '', received_at: tracking.position_received_at ?? '', source: 'authenticated rider device' }]} />
          <p className={'location-freshness ' + (tracking.gps_stale ? 'stale' : '')}>{tracking.gps_stale ? 'Last known position — GPS is stale.' : 'Most recent position received.'} Recorded {formatTime(tracking.position_recorded_at)}.</p>
        </> : <Empty title="No rider position received" detail="The map appears after the assigned rider shares an actual device position." />}
      </article>
    </section>}
    <Notice><strong>Location accuracy</strong><p>This page shows the last actual GPS position and its timestamp. It does not invent locations, traffic conditions, or an ETA.</p></Notice>
  </>
}

function Workspace({ user, token, onSignOut }: { user: User; token: string; onSignOut: () => void }) {
  const [apiConnected, setApiConnected] = useState<boolean | null>(null)
  useEffect(() => { void checkApi().then(setApiConnected) }, [])
  const content = user.role === 'rider' ? <RiderWorkspace token={token} />
    : user.role === 'customer' ? <CustomerWorkspace token={token} />
      : <DispatcherWorkspace token={token} role={user.role} />
  return <div className="app-shell"><header className="topbar">
    <div className="brand"><span className="brand-mark small">SF</span><span>OpttRoute <small>SID'S FARM</small></span></div>
    <div className="account"><span>{user.full_name} · {user.role.replace('_', ' ')}</span><span className={'connection ' + (apiConnected ? 'connected' : '')}><i />{apiConnected ? 'Connected' : apiConnected === false ? 'Offline' : 'Checking'}</span><button className="quiet-button" onClick={onSignOut}>Sign out</button></div>
  </header><main className={'workspace ' + (user.role === 'rider' || user.role === 'customer' ? 'mobile-workspace' : '')}>
    {content}<footer className="footnote">Shared operations backend · demo records are visibly labelled · GPS appears only after actual device input.</footer>
  </main></div>
}

export default function App() {
  const [session, setSession] = useState<{ user: User; token: string } | null>(null)
  const [restoring, setRestoring] = useState(true)
  const navigate = useNavigate()
  useEffect(() => {
    const expireSession = () => {
      sessionStorage.removeItem('optrroute-token')
      setSession(null)
      navigate('/sign-in', { replace: true })
    }
    window.addEventListener('optrroute:session-expired', expireSession)
    return () => window.removeEventListener('optrroute:session-expired', expireSession)
  }, [navigate])
  useEffect(() => {
    const token = sessionStorage.getItem('optrroute-token')
    if (!token) { setRestoring(false); return }
    void currentUser(token).then(user => setSession({ user, token }))
      .catch(() => sessionStorage.removeItem('optrroute-token')).finally(() => setRestoring(false))
  }, [])
  function signedIn(user: User, token: string) { sessionStorage.setItem('optrroute-token', token); setSession({ user, token }); navigate('/') }
  function signOut() { sessionStorage.removeItem('optrroute-token'); setSession(null); navigate('/sign-in') }
  if (restoring) return <main className="signin-wrap"><p className="muted">Restoring your secure session…</p></main>
  return <Routes>
    <Route path="/sign-in" element={session ? <Navigate to="/" replace /> : <SignIn onSignedIn={signedIn} />} />
    <Route path="/" element={session ? <Workspace user={session.user} token={session.token} onSignOut={signOut} /> : <Navigate to="/sign-in" replace />} />
    <Route path="*" element={<Navigate to="/" replace />} />
  </Routes>
}
