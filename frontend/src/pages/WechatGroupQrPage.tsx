import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { clearAuthSession, tokenManager } from '../api/auth'

type QrGroup = {
  slug: string
  path: string
  title: string
  key: string
  hidden?: boolean
  updated_at?: string | null
}

type Editor = {
  originalSlug: string | null
  path: string
  title: string
}

type AdminFetch = (path: string, init?: RequestInit) => Promise<Response>

const EMPTY_EDITOR: Editor = { originalSlug: null, path: '', title: '' }
const RENEWAL_INTERVAL = 7 * 24 * 60 * 60 * 1000
const PANEL = 'rounded-2xl border border-white/10 bg-[#181818]'
const FIELD = 'block w-full rounded-xl border border-white/15 bg-black/25 px-3 py-2.5 text-sm text-zinc-100 outline-none focus:border-emerald-400/60'
const BUTTON = 'rounded-lg border border-white/15 px-3 py-2 text-sm text-zinc-200 hover:bg-white/10 disabled:opacity-50'
const PRIMARY = 'rounded-lg bg-emerald-400 px-3 py-2 text-sm font-semibold text-zinc-950 hover:bg-emerald-300 disabled:opacity-50'
const TIME_FORMAT = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
})

function buildApiUrl(path: string): string {
  return `${import.meta.env.BASE_URL}api/v1/site/${path}`
}

function assetUrl(group: QrGroup, version = 0): string {
  const url = buildApiUrl(`assets/${group.key}.webp`)
  return version ? `${url}?v=${version}` : url
}

function qrEndpoint(slug: string): string {
  return `qr-groups/${encodeURIComponent(slug)}`
}

function updatedAt(group: QrGroup): number {
  return Date.parse(group.updated_at ?? '')
}

function formatUpdatedAt(group: QrGroup): string {
  const time = updatedAt(group)
  return Number.isFinite(time) ? TIME_FORMAT.format(time) : '时间未知'
}

async function responseError(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown }
    if (typeof payload.detail === 'string' && payload.detail) return payload.detail
  } catch {
    // Fall through to the status-based message.
  }
  return `请求失败（HTTP ${response.status}）`
}

function PublicQrPage() {
  const { slug = '' } = useParams<{ slug: string }>()
  const [group, setGroup] = useState<QrGroup | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    const controller = new AbortController()
    setGroup(null)
    setLoading(true)

    async function load() {
      try {
        const response = await fetch(buildApiUrl(qrEndpoint(slug)), { signal: controller.signal })
        if (!response.ok) throw new Error(await responseError(response))
        const item = (await response.json()) as QrGroup
        if (!controller.signal.aborted) setGroup(item)
      } catch {
        // Unavailable and hidden routes share the same public view.
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }

    void load()
    return () => controller.abort()
  }, [slug])

  return (
    <main className="relative flex min-h-svh flex-col items-center justify-center bg-[#111] px-4 py-8 text-zinc-100 sm:px-8">
      {loading && <p className="text-sm text-zinc-500">二维码读取中…</p>}
      {group && (
        <>
          <h1 className="mb-5 text-center text-lg font-semibold">{group.title}</h1>
          <img
            src={assetUrl(group)}
            alt={group.title}
            className="h-auto max-h-[96svh] w-full max-w-[min(92vw,560px)] select-none object-contain"
            decoding="async"
          />
          <p aria-label="二维码最近更新时间" className="fixed bottom-3 left-1/2 w-[min(92vw,560px)] -translate-x-1/2 text-center text-xs font-semibold text-red-400">
            最近一次二维码图片更新时间：{formatUpdatedAt(group)}
          </p>
        </>
      )}
      {!loading && !group && <p className="text-lg font-semibold">此二维码暂不可用</p>}
    </main>
  )
}

function QrShare({ group }: { group: QrGroup }) {
  const url = new URL(`${import.meta.env.BASE_URL}qr/${group.slug}`, window.location.origin).href
  const [png, setPng] = useState('')
  const [error, setError] = useState(false)

  useEffect(() => {
    let active = true
    async function generate() {
      try {
        const { toDataURL } = await import('qrcode')
        const data = await toDataURL(url, { scale: 16, margin: 4, errorCorrectionLevel: 'M' })
        if (active) setPng(data)
      } catch {
        if (active) setError(true)
      }
    }
    void generate()
    return () => { active = false }
  }, [url])

  return (
    <section className="min-w-0">
      <h2 className="text-sm font-semibold">分享二维码</h2>
      <p className="mt-1 text-xs text-zinc-400">扫码打开公开页。更换群码图片后，分享二维码仍可使用。</p>
      {group.hidden ? (
        <p className="mt-2 break-all text-xs text-zinc-500">{url}（已隐藏）</p>
      ) : (
        <a href={url} target="_blank" rel="noreferrer" className="mt-2 block break-all text-xs text-emerald-300 underline underline-offset-4">{url}</a>
      )}
      {png ? (
        <>
          <img src={png} alt="公开地址的分享二维码" className="mt-3 h-40 w-40 rounded-lg" />
          <a href={png} download={`${group.slug}-link-qr.png`} className={`${BUTTON} mt-3 inline-block`}>下载二维码 PNG</a>
        </>
      ) : (
        <p role="status" className="mt-3 text-xs text-zinc-400">{error ? '生成失败，请重新打开此条目' : '正在生成二维码…'}</p>
      )}
    </section>
  )
}

function GroupImage({ group, adminFetch, version }: { group: QrGroup; adminFetch: AdminFetch; version: number }) {
  const [preview, setPreview] = useState('')
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    if (!group.hidden) return
    const controller = new AbortController()
    let objectUrl = ''
    async function load() {
      setLoadState('loading')
      try {
        const response = await adminFetch(`${qrEndpoint(group.slug)}/image`, { signal: controller.signal })
        const blob = await response.blob()
        if (!controller.signal.aborted) {
          objectUrl = URL.createObjectURL(blob)
          setPreview(objectUrl)
        }
      } catch {
        if (!controller.signal.aborted) setFailed(true)
      }
    }
    void load()
    return () => {
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [adminFetch, group.hidden, group.slug])

  const src = group.hidden ? preview : assetUrl(group, version)
  return (
    <section>
      <h2 className="text-sm font-semibold">群码图片</h2>
      {src ? (
        <img src={src} alt={group.title} className="mt-3 max-h-64 max-w-full rounded-lg bg-white object-contain" />
      ) : (
        <p role="status" className="mt-3 text-xs text-zinc-400">{failed ? '图片加载失败' : '正在加载图片…'}</p>
      )}
    </section>
  )
}

function AdminQrPage() {
  const navigate = useNavigate()
  const { pathname, search } = useLocation()
  const requestedKey = new URLSearchParams(search).get('edit')
  const returnTo = pathname + search
  const [groups, setGroups] = useState<QrGroup[]>([])
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [loadError, setLoadError] = useState('')
  const [editor, setEditor] = useState<Editor>(EMPTY_EDITOR)
  const [oldestFirst, setOldestFirst] = useState(true)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<{ message: string; error?: boolean } | null>(null)
  const [confirmDelete, setConfirmDelete] = useState<QrGroup | null>(null)
  const [version, setVersion] = useState(0)
  const pathInput = useRef<HTMLInputElement>(null)
  const imageInput = useRef<HTMLInputElement>(null)
  const deleteDialog = useRef<HTMLDialogElement>(null)

  const adminFetch = useCallback<AdminFetch>(async (path, init) => {
    const login = () => navigate(`/login?next=${encodeURIComponent(returnTo)}`, { replace: true })
    const token = tokenManager.get()
    if (!token) {
      login()
      throw new Error('请先登录')
    }
    const response = await fetch(buildApiUrl(path), {
      ...init,
      headers: { ...init?.headers, Authorization: `Bearer ${token}` },
    })
    if (response.status === 401 && !init?.signal?.aborted) {
      clearAuthSession()
      login()
    }
    if (!response.ok) {
      throw new Error(response.status === 403 ? '当前账号没有管理员权限' : await responseError(response))
    }
    return response
  }, [navigate, returnTo])

  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      try {
        const response = await adminFetch('qr-groups/admin', { signal: controller.signal })
        const { items } = (await response.json()) as { items: QrGroup[] }
        if (controller.signal.aborted) return
        const item = items.find((entry) => entry.key === requestedKey)
        setGroups(items)
        setEditor(item ? { originalSlug: item.slug, path: item.slug, title: item.title } : EMPTY_EDITOR)
        setFeedback(requestedKey && !item ? { message: '这个二维码已不存在', error: true } : null)
        setLoadState('ready')
        if (item) requestAnimationFrame(() => {
          if (!controller.signal.aborted) imageInput.current?.focus()
        })
      } catch (error) {
        if (controller.signal.aborted) return
        setLoadError(error instanceof Error ? error.message : '列表加载失败')
        setLoadState('error')
      }
    }
    void load()
    return () => controller.abort()
  }, [adminFetch, requestedKey])

  useEffect(() => {
    const dialog = deleteDialog.current
    if (confirmDelete && dialog && !dialog.open) dialog.showModal()
    if (!confirmDelete && dialog?.open) dialog.close()
  }, [confirmDelete])

  function select(item?: QrGroup) {
    setEditor(item ? { originalSlug: item.slug, path: item.slug, title: item.title } : EMPTY_EDITOR)
    setFeedback(null)
    if (imageInput.current) imageInput.current.value = ''
    pathInput.current?.focus()
  }

  async function mutate(action: () => Promise<void>) {
    setBusy(true)
    setFeedback(null)
    try {
      await action()
    } catch (error) {
      setFeedback({ message: error instanceof Error ? error.message : '操作失败', error: true })
    } finally {
      setBusy(false)
    }
  }

  function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const originalSlug = editor.originalSlug
    const image = imageInput.current?.files?.[0]
    const path = editor.path.trim()
    const title = editor.title.trim()
    if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(path) || !title) {
      setFeedback({ message: '请填写有效的公开路径和标题', error: true })
      return
    }
    if (!originalSlug && !image) {
      setFeedback({ message: '请选择群码图片', error: true })
      return
    }

    const formData = new FormData()
    formData.append('path', `/qr/${path}`)
    formData.append('title', title)
    if (image) formData.append('image', image)
    void mutate(async () => {
      const response = await adminFetch(originalSlug ? qrEndpoint(originalSlug) : 'qr-groups', {
        method: originalSlug ? 'PUT' : 'POST',
        body: formData,
      })
      const saved = (await response.json()) as QrGroup
      setGroups((current) => [...current.filter((item) => item.slug !== originalSlug), saved])
      setEditor({ originalSlug: saved.slug, path: saved.slug, title: saved.title })
      if (imageInput.current) imageInput.current.value = ''
      if (image) setVersion((current) => current + 1)
      setFeedback({ message: originalSlug ? '修改已保存' : '二维码已创建' })
    })
  }

  function toggleVisibility(item: QrGroup) {
    void mutate(async () => {
      const response = await adminFetch(`${qrEndpoint(item.slug)}/visibility`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ hidden: !item.hidden }),
      })
      const saved = (await response.json()) as QrGroup
      setGroups((current) => current.map((group) => group.slug === saved.slug ? saved : group))
      setFeedback({ message: saved.hidden ? '已隐藏公开页' : '公开页已恢复' })
    })
  }

  function remove(item: QrGroup) {
    setConfirmDelete(null)
    void mutate(async () => {
      await adminFetch(qrEndpoint(item.slug), { method: 'DELETE' })
      setGroups((current) => current.filter((group) => group.slug !== item.slug))
      if (editor.originalSlug === item.slug) select()
      setFeedback({ message: '二维码已删除' })
    })
  }

  const selected = groups.find((item) => item.slug === editor.originalSlug)
  const now = Date.now()
  const sorted = [...groups].sort((a, b) => {
    const first = updatedAt(a)
    const second = updatedAt(b)
    if (!Number.isFinite(first) || !Number.isFinite(second)) {
      return Number(Number.isFinite(second)) - Number(Number.isFinite(first)) || a.slug.localeCompare(b.slug)
    }
    return (oldestFirst ? first - second : second - first) || a.slug.localeCompare(b.slug)
  })
  const dueCount = groups.filter((item) => !item.hidden && now - updatedAt(item) >= RENEWAL_INTERVAL).length

  return (
    <main className="min-h-svh bg-[#111] px-4 py-6 text-zinc-100 sm:px-8 sm:py-9">
      <div className="mx-auto max-w-7xl">
        <header className="flex flex-wrap items-center justify-between gap-3">
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">二维码管理</h1>
          <button type="button" onClick={() => navigate('/')} className={BUTTON}>返回首页</button>
        </header>

        {loadState === 'loading' && <p role="status" className="mt-6 text-sm text-zinc-400">正在读取二维码列表…</p>}
        {loadState === 'error' && <p role="alert" className="mt-6 text-sm text-red-300">{loadError}</p>}
        {loadState === 'ready' && (
          <>
            {feedback && (
              <p role={feedback.error ? 'alert' : 'status'} className={`mt-4 text-sm ${feedback.error ? 'text-red-300' : 'text-emerald-300'}`}>
                {feedback.message}
              </p>
            )}
            <div className="mt-5 grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(22rem,0.75fr)]">
              <section className={`${PANEL} min-w-0 p-4 sm:p-6 lg:col-start-1 lg:row-start-1`}>
                <form onSubmit={handleSave}>
                  <fieldset disabled={busy} className="min-w-0 space-y-4 disabled:opacity-60">
                    <h2 className="text-lg font-semibold">{selected ? '编辑二维码' : '新增二维码'}</h2>
                    <label className="block space-y-1.5">
                      <span className="text-sm text-zinc-300">公开路径</span>
                      <span className="flex items-center gap-2">
                        <span className="shrink-0 text-sm text-zinc-400">/qr/</span>
                        <input
                          ref={pathInput}
                          aria-label="二维码公开路径"
                          value={editor.path}
                          onChange={(event) => setEditor((current) => ({ ...current, path: event.target.value }))}
                          autoComplete="off"
                          spellCheck={false}
                          pattern={'[a-z0-9][a-z0-9\\-]{0,63}'}
                          maxLength={64}
                          required
                          className={`${FIELD} min-w-0`}
                        />
                      </span>
                      <span className="block text-xs text-zinc-400">
                        {selected && editor.path !== selected.slug
                          ? '修改路径后，原链接和对应的分享二维码将失效。'
                          : '使用小写字母、数字或连字符。'}
                      </span>
                    </label>
                    <label className="block space-y-1.5">
                      <span className="text-sm text-zinc-300">标题</span>
                      <input
                        aria-label="二维码标题"
                        value={editor.title}
                        onChange={(event) => setEditor((current) => ({ ...current, title: event.target.value }))}
                        maxLength={120}
                        required
                        className={FIELD}
                      />
                    </label>
                    <label className="block space-y-1.5">
                      <span className="text-sm text-zinc-300">{selected ? '更换群码图片（可选）' : '群码图片'}</span>
                      <input
                        ref={imageInput}
                        aria-label="选择二维码图片"
                        type="file"
                        accept="image/*"
                        required={!selected}
                        className={`${FIELD} block cursor-pointer text-zinc-400 file:mr-3 file:rounded-md file:border-0 file:bg-white/10 file:px-2 file:py-1 file:text-xs file:text-zinc-100`}
                      />
                    </label>
                    <button type="submit" className={PRIMARY}>{selected ? '保存修改' : '创建二维码'}</button>
                  </fieldset>
                </form>
                {selected && (
                  <div className="mt-5 grid gap-5 border-t border-white/10 pt-5 sm:grid-cols-2">
                    <GroupImage key={`${selected.slug}:${selected.hidden}:${version}`} group={selected} adminFetch={adminFetch} version={version} />
                    <QrShare key={selected.slug} group={selected} />
                  </div>
                )}
              </section>

              <aside className={`${PANEL} row-start-1 min-w-0 overflow-hidden lg:col-start-2`} aria-label="二维码列表">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/10 p-4 sm:px-5">
                  <div>
                    <h2 className="text-lg font-semibold">二维码列表 <span className="ml-1 text-sm font-normal text-zinc-400">{groups.length}</span></h2>
                    <p className="mt-1 text-xs text-zinc-400">满 7 天提醒更新{dueCount > 0 && ` · ${dueCount} 个待更新`}</p>
                  </div>
                  <button type="button" disabled={busy} onClick={() => select()} className={PRIMARY}>+ 新增</button>
                  <label className="flex w-full items-center justify-between gap-2 text-xs text-zinc-400">
                    图片更新时间
                    <select value={oldestFirst ? 'asc' : 'desc'} onChange={(event) => setOldestFirst(event.target.value === 'asc')} className="rounded-md border border-white/15 bg-[#181818] px-2 py-1.5 text-zinc-200">
                      <option value="asc">最早在前</option>
                      <option value="desc">最新在前</option>
                    </select>
                  </label>
                </div>
                {sorted.length === 0 && <p className="p-5 text-sm text-zinc-400">还没有二维码</p>}
                <ul className="max-h-[55svh] divide-y divide-white/10 overflow-y-auto lg:max-h-[70svh]">
                  {sorted.map((item) => {
                    const overdue = !item.hidden && now - updatedAt(item) >= RENEWAL_INTERVAL
                    return (
                      <li key={item.slug} className={`px-4 py-3 sm:px-5 ${item.slug === selected?.slug ? 'bg-emerald-400/10' : ''}`}>
                        <div className="flex items-start justify-between gap-2">
                          <h3 className="min-w-0 break-words text-sm font-medium">{item.title}</h3>
                          {item.hidden && <span className="shrink-0 text-xs text-zinc-400">已隐藏</span>}
                          {overdue && <span className="shrink-0 text-xs font-medium text-amber-300">待更新</span>}
                        </div>
                        <p className="mt-1 break-all text-xs text-zinc-400">{item.path}</p>
                        <p className="mt-1 text-xs text-zinc-400">换图时间 {formatUpdatedAt(item)}</p>
                        <div className="mt-2 flex flex-wrap gap-2">
                          <button type="button" aria-label={`编辑 ${item.title}`} disabled={busy} className={BUTTON} onClick={() => select(item)}>编辑</button>
                          <button type="button" aria-label={`${item.hidden ? '恢复公开' : '隐藏'} ${item.title}`} disabled={busy} className={BUTTON} onClick={() => toggleVisibility(item)}>
                            {item.hidden ? '恢复公开' : '隐藏'}
                          </button>
                          <button type="button" aria-label={`删除 ${item.title}`} disabled={busy} className={`${BUTTON} text-red-300`} onClick={() => setConfirmDelete(item)}>删除</button>
                        </div>
                      </li>
                    )
                  })}
                </ul>
              </aside>
            </div>
          </>
        )}
        <dialog ref={deleteDialog} onClose={() => setConfirmDelete(null)} className="fixed inset-0 m-auto w-[min(90vw,26rem)] rounded-2xl border border-white/15 bg-[#202020] p-5 text-zinc-100 backdrop:bg-black/65" aria-labelledby="delete-qr-title">
          {confirmDelete && (
            <>
              <h2 id="delete-qr-title" className="text-lg font-semibold">删除二维码？</h2>
              <p className="mt-2 break-words text-sm text-zinc-300">删除「{confirmDelete.title}」后，公开页和图片将无法访问，此操作无法撤销。</p>
              <div className="mt-5 flex justify-end gap-2">
                <button type="button" autoFocus className={BUTTON} onClick={() => setConfirmDelete(null)}>取消</button>
                <button type="button" className="rounded-lg bg-red-400 px-3 py-2 text-sm font-semibold text-zinc-950 hover:bg-red-300" onClick={() => remove(confirmDelete)}>确认删除</button>
              </div>
            </>
          )}
        </dialog>
      </div>
    </main>
  )
}

export default function WechatGroupQrPage({ adminMode = false }: { adminMode?: boolean }) {
  return adminMode ? <AdminQrPage /> : <PublicQrPage />
}
