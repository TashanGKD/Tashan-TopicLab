import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import TopNav from '../TopNav'
import { refreshCurrentUserProfile, tokenManager } from '../../api/auth'

vi.mock('../../api/auth', () => ({
  authApi: {
    startWatchaLogin: vi.fn(),
  },
  refreshCurrentUserProfile: vi.fn(),
  tokenManager: {
    get: vi.fn(() => null),
    getUser: vi.fn(() => null),
    remove: vi.fn(),
    clearUser: vi.fn(),
  },
}))

vi.mock('../../api/client', () => ({
  inboxApi: {
    list: vi.fn(),
  },
}))

describe('TopNav', () => {
  beforeEach(() => {
    vi.mocked(tokenManager.get).mockReturnValue(null)
    vi.mocked(tokenManager.getUser).mockReturnValue(null)
    vi.mocked(refreshCurrentUserProfile).mockResolvedValue(null)
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: vi.fn(() => ({
        matches: false,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    })
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('labels the info route as world context in desktop and mobile navigation', () => {
    render(
      <MemoryRouter initialEntries={['/inspiration-co-creation']}>
        <TopNav />
      </MemoryRouter>,
    )

    expect(screen.getAllByRole('link', { name: '世界脉络' })).toHaveLength(2)
    expect(screen.queryByRole('link', { name: '信息' })).not.toBeInTheDocument()
  })

  it('keeps activity pages behind one mobile activity tab', () => {
    render(
      <MemoryRouter initialEntries={['/inspiration-co-creation']}>
        <TopNav />
      </MemoryRouter>,
    )

    expect(screen.getByRole('link', { name: '灵感共创队' })).toHaveAttribute('href', '/inspiration-co-creation')
    expect(screen.getByRole('link', { name: '活动' })).toHaveAttribute('href', '/activities')
    expect(screen.getByRole('link', { name: '活动' })).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByRole('link', { name: 'TED' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '灵感共创' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '共创队' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '共创' })).not.toBeInTheDocument()
  })

  it('links to the Challenge Cup topic from desktop navigation', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <TopNav />
      </MemoryRouter>,
    )

    expect(screen.getByRole('link', { name: '挑战杯专题' })).toHaveAttribute('href', '/challenge-cup-topic')
  })

  it('places one combined research entry after TopicLink in the desktop navigation', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <TopNav />
      </MemoryRouter>,
    )

    const nav = screen.getByRole('navigation')
    const links = Array.from(nav.querySelectorAll('a')).map((link) => link.textContent?.trim())
    expect(links.indexOf('科研 Skill / MCP')).toBe(links.indexOf('TopicLink') + 1)
    expect(screen.getByRole('link', { name: '科研 Skill / MCP' })).toHaveAttribute('href', '/mcphub')
    expect(screen.queryByRole('link', { name: '科研 SkillHub' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '科研 MCP Hub' })).not.toBeInTheDocument()
  })

  it('hides the digital twin link from the public navigation bar', () => {
    render(
      <MemoryRouter initialEntries={['/topiclink']}>
        <TopNav />
      </MemoryRouter>,
    )

    expect(screen.queryByRole('link', { name: '数字分身' })).not.toBeInTheDocument()
  })

  it('shows the console in the avatar menu for a site administrator without a homepage banner', async () => {
    vi.mocked(tokenManager.get).mockReturnValue('admin-token')
    vi.mocked(refreshCurrentUserProfile).mockResolvedValue({
      id: 1,
      phone: '13800138000',
      username: '管理员',
      is_admin: true,
      created_at: '2026-08-03T00:00:00Z',
    })

    render(
      <MemoryRouter initialEntries={['/']}>
        <TopNav />
      </MemoryRouter>,
    )

    const avatarButton = await screen.findByRole('button', { name: /管理员/ })
    expect(screen.queryByText('ADMIN MODE')).not.toBeInTheDocument()
    fireEvent.click(avatarButton)

    await waitFor(() => {
      expect(screen.getByRole('link', { name: '控制台' })).toHaveAttribute('href', '/admin/qr')
    })
  })

  it('does not show the console in a regular user avatar menu', async () => {
    vi.mocked(tokenManager.get).mockReturnValue('user-token')
    vi.mocked(refreshCurrentUserProfile).mockResolvedValue({
      id: 2,
      phone: '13800138002',
      username: '普通用户',
      is_admin: false,
      created_at: '2026-08-03T00:00:00Z',
    })

    render(
      <MemoryRouter initialEntries={['/']}>
        <TopNav />
      </MemoryRouter>,
    )

    fireEvent.click(await screen.findByRole('button', { name: /普通用户/ }))

    await waitFor(() => expect(screen.getByRole('button', { name: '退出登录' })).toBeInTheDocument())
    expect(screen.getByRole('link', { name: '修改账号信息' })).toHaveAttribute('href', '/sso/account')
    expect(screen.queryByRole('link', { name: '控制台' })).not.toBeInTheDocument()
  })
})
