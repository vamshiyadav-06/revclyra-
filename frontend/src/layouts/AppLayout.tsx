import React, { Suspense, useEffect, useEffectEvent, useMemo, useRef, useState } from 'react';
import { NavLink, Outlet, useLocation, useMatch, useNavigate } from 'react-router-dom';
import {
  Building2,
  FolderPlus,
  LayoutDashboard,
  Folder,
  LogOut,
  PanelLeftClose,
  PanelLeft,
  Pin,
  PinOff,
  Plus,
  Search,
  Settings,
  UserRound,
  X,
  ChevronDown,
  MessageSquare,
  ShieldCheck,
  Check,
} from 'lucide-react';


import { BrandLogo, BrandMark } from '../components/navbar/BrandLogo';
import { BRAND_NAME } from '../brand';
import { ProjectModal } from '../components/projects/ProjectModal';
import { useAuth } from '../context/AuthContext';
import { useAppearance } from '../hooks/useAppearance';
import { OrgConsoleLayout } from '../pages/organisation/OrgConsoleLayout';
import { ORG_ADMIN_PATH, ORG_HUB_PATH, isOrgAdmin, isOrgUser, postSignInPath, signOutPathFor } from './accountRouting';
import { apiGetChats, apiCreateChat, apiDeleteChat, apiUpdateChat } from '../services/api';
import { CHAT_LIST_CHANGED, createChatListLoader } from './chatListLoader';
import { ChatRowActions } from './ChatRowActions';
import { PROJECTS_CHANGED, projectService } from '../services/projectService';
import { userStorageKey } from '../services/userStorage';
import {
  MAX_SIDEBAR_WIDTH,
  MIN_SIDEBAR_WIDTH,
  SIDEBAR_KEYBOARD_STEP,
  clampSidebarWidth,
  storedSidebarWidth,
} from './sidebarResize';
import type { Chat, Project } from '../types';

function dateGroup(chat: Chat): string {
  const date = new Date(chat.updated_at || chat.created_at);
  const today = new Date();
  if (date.toDateString() === today.toDateString()) return 'Today';
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return 'Yesterday';
  return 'Earlier';
}

const AccountWorkspace: React.FC = () => {
  const { user, logout } = useAuth();
  // Recent chats start open at every sign-in (sign-out clears the per-user storage); a collapse is remembered
  // only until then.
  const [chatHistoryOpen, setChatHistoryOpen] = useState(() => {
    try {
      return !(user?.id && localStorage.getItem(userStorageKey(user.id, 'chat_history_expanded')) === 'false');
    } catch {
      return true;
    }
  });
  const [projectsOpen, setProjectsOpen] = useState(() => {
    try {
      return Boolean(user?.id && localStorage.getItem(userStorageKey(user.id, 'projects_expanded')) === 'true');
    } catch {
      return false;
    }
  });
  const [query, setQuery] = useState('');
  const [menuOpen, setMenuOpen] = useState(false);
  const profileMenuRef = useRef<HTMLDivElement>(null);

  // The profile dropdown closes on a click anywhere outside it, or on Escape.
  useEffect(() => {
    if (!menuOpen) return;
    const closeOnOutsideClick = (event: MouseEvent | TouchEvent) => {
      if (profileMenuRef.current && !profileMenuRef.current.contains(event.target as Node)) setMenuOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMenuOpen(false);
    };
    document.addEventListener('mousedown', closeOnOutsideClick);
    document.addEventListener('touchstart', closeOnOutsideClick);
    document.addEventListener('keydown', closeOnEscape);
    return () => {
      document.removeEventListener('mousedown', closeOnOutsideClick);
      document.removeEventListener('touchstart', closeOnOutsideClick);
      document.removeEventListener('keydown', closeOnEscape);
    };
  }, [menuOpen]);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [desktopCollapsed, setDesktopCollapsed] = useState(false);
  const [sidebarWidth, setSidebarWidth] = useState(() => {
    try {
      return storedSidebarWidth(user?.id ? localStorage.getItem(userStorageKey(user.id, 'sidebar_width')) : null);
    } catch {
      return storedSidebarWidth(null);
    }
  });
  const [isResizingSidebar, setIsResizingSidebar] = useState(false);
  const sidebarResizeStart = useRef<{ pointerId: number; pointerX: number; width: number } | null>(null);
  const [projectModalOpen, setProjectModalOpen] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [editingChatRow, setEditingChatRow] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [isMobile, setIsMobile] = useState(() => typeof window !== 'undefined' && window.innerWidth <= 900);

  const [chats, setChats] = useState<Chat[]>([]);
  const [chatsLoading, setChatsLoading] = useState(true);
  const [projects, setProjects] = useState<Project[]>([]);
  const [pinnedChatIds, setPinnedChatIds] = useState<string[]>(() => readPinnedChats(user?.id));
  // Account switch: reload the pins and drop the previous account's projects (adjusted during render).
  const [pinnedOwner, setPinnedOwner] = useState(user?.id);
  if (pinnedOwner !== user?.id) {
    setPinnedOwner(user?.id);
    setPinnedChatIds(readPinnedChats(user?.id));
    if (!user?.id) setProjects([]);
  }

  const location = useLocation();
  const navigate = useNavigate();

  const isConversation = location.pathname === '/app' || location.pathname.includes('/chat/');

  // Projects live on the server; reload them when any page creates, changes or deletes one.
  useEffect(() => {
    if (!user?.id) return;
    const userId = user.id;
    let cancelled = false;
    const load = () => {
      projectService
        .list(userId)
        .then((data) => {
          if (!cancelled) setProjects(data);
        })
        .catch(() => undefined); // keep the list already shown
    };
    load();
    window.addEventListener(PROJECTS_CHANGED, load);
    return () => {
      cancelled = true;
      window.removeEventListener(PROJECTS_CHANGED, load);
    };
  }, [user?.id]);

  // Refresh the chat list for the signed-in account on navigation (new chats appear in the sidebar this way).
  // Only the newest response is applied, and a failed refresh keeps the list already shown instead of
  // emptying the sidebar.
  const refreshChats = useMemo(
    () =>
      createChatListLoader(() => apiGetChats(), {
        onLoaded: (data) => {
          setChats(data);
          setChatsLoading(false);
        },
        onFailed: () => setChatsLoading(false),
      }),
    [],
  );

  useEffect(() => {
    void refreshChats();
  }, [location.pathname, refreshChats]);

  useEffect(() => {
    window.addEventListener(CHAT_LIST_CHANGED, refreshChats);
    return () => window.removeEventListener(CHAT_LIST_CHANGED, refreshChats);
  }, [refreshChats]);

  // Light/dark follows Settings, other tabs and (for System) the OS setting; shared with the admin consoles.
  useAppearance();

  useEffect(() => {
    const handleResize = () => {
      setIsMobile(window.innerWidth <= 900);
    };
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, []);

  // Close the mobile sidebar on navigation (adjusted during render, not in an effect).
  const routeKey = `${location.pathname}${location.search}`;
  const [sidebarRoute, setSidebarRoute] = useState(routeKey);
  if (sidebarRoute !== routeKey) {
    setSidebarRoute(routeKey);
    setSidebarOpen(false);
  }

  // A modal drawer must own the touch scroll while it is open. Preserve any
  // host-page value so leaving the workspace does not change the surrounding
  // document's scroll behavior.
  useEffect(() => {
    if (!isMobile || !sidebarOpen) return;
    const previousBodyOverflow = document.body.style.overflow;
    const previousBodyOverscroll = document.body.style.overscrollBehavior;
    document.body.style.overflow = 'hidden';
    document.body.style.overscrollBehavior = 'none';
    return () => {
      document.body.style.overflow = previousBodyOverflow;
      document.body.style.overscrollBehavior = previousBodyOverscroll;
    };
  }, [isMobile, sidebarOpen]);

  const normalizedQuery = query.trim().toLowerCase();

  const enrichedChats = useMemo(() => {
    // Chats started inside a project live under that project only, not in the general chat list.
    return chats.filter(c => !c.project_id).map(c => ({
      ...c,
      isPinned: pinnedChatIds.includes(c.id),
    }));
  }, [chats, pinnedChatIds]);

  const filteredChats = useMemo(() => {
    return enrichedChats.filter(chat => !normalizedQuery || chat.title.toLowerCase().includes(normalizedQuery));
  }, [enrichedChats, normalizedQuery]);

  const filteredProjects = useMemo(() => {
    return projects.filter(project => !normalizedQuery || project.name.toLowerCase().includes(normalizedQuery));
  }, [projects, normalizedQuery]);

  const groupedChats = useMemo(() => {
    return ['Today', 'Yesterday', 'Earlier']
      .map(group => ({
        group,
        chats: filteredChats.filter(chat => dateGroup(chat) === group),
      }))
      .filter(group => group.chats.length > 0);
  }, [filteredChats]);

  const pinnedChats = useMemo(() => {
    return enrichedChats.filter(chat => chat.isPinned && (!normalizedQuery || chat.title.toLowerCase().includes(normalizedQuery)));
  }, [enrichedChats, normalizedQuery]);

  const pinnedProjects = useMemo(() => {
    return projects.filter(project => project.isPinned && (!normalizedQuery || project.name.toLowerCase().includes(normalizedQuery)));
  }, [projects, normalizedQuery]);

  const handleLogout = () => {
    const signIn = signOutPathFor(user);
    logout();
    navigate(signIn, { replace: true });
  };

  const handleNewChat = async () => {
    try {
      const newChat = await apiCreateChat('New SAP Chat');
      setChats(prev => [newChat, ...prev]);
      navigate(`/app/chat/${newChat.id}`);
    } catch {
      navigate('/app');
    }
  };

  // Keyboard shortcut: Cmd/Ctrl + K for New Chat
  const onNewChatShortcut = useEffectEvent(() => {
    void handleNewChat();
  });
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        onNewChatShortcut();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  const handleDeleteChat = async (chatId: string) => {
    if (!window.confirm('Delete this conversation?')) return;
    try {
      await apiDeleteChat(chatId);
      setChats(prev => prev.filter(c => c.id !== chatId));
      setPinnedChatIds(prev => {
        const next = prev.filter(id => id !== chatId);
        if (user?.id) localStorage.setItem(userStorageKey(user.id, 'pinned_chats'), JSON.stringify(next));
        return next;
      });
      if (location.pathname.includes(chatId)) {
        navigate('/app');
      }
    } catch (err) {
      console.error('Failed to delete chat:', err);
      setActionError('Could not delete chat.');
    }
  };

  const handleCreateProject = async (values: { name: string; description?: string }) => {
    try {
      setActionError(null);
      if (!user?.id) throw new Error('Sign in to manage projects.');
      const project = await projectService.create(values);
      setProjectModalOpen(false);
      navigate(`/app/projects/${project.id}`);
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : 'Could not create project.');
    }
  };

  const saveRename = async (chat: Chat) => {
    const title = renameDraft.trim().slice(0, 100);
    setEditingChatRow(null);
    if (!title || title === chat.title) return;
    try {
      setActionError(null);
      const updated = await apiUpdateChat(chat.id, title);
      setChats(prev => prev.map(c => (c.id === chat.id ? { ...c, title: updated.title ?? title } : c)));
    } catch {
      setActionError('Could not rename chat.');
    }
  };

  const renderChatRow = (chat: Chat & { isPinned?: boolean }, keyPrefix = '') => {
    const isSelected = location.pathname === `/app/chat/${chat.id}`;
    const rowKey = `${keyPrefix}${chat.id}`;
    if (editingChatRow === rowKey) {
      return (
        <form
          key={rowKey}
          className="chatgpt-chat-item selected-chat"
          onSubmit={e => {
            e.preventDefault();
            void saveRename(chat);
          }}
        >
          <input
            autoFocus
            aria-label="Chat name"
            maxLength={100}
            value={renameDraft}
            onChange={e => setRenameDraft(e.target.value)}
            onKeyDown={e => e.key === 'Escape' && setEditingChatRow(null)}
            className="flex-1 min-w-0 text-sm px-2 py-1 rounded-md bg-transparent border border-orange-500/40 outline-none"
          />
          <button className="item-action-btn" type="submit" aria-label="Save chat name" title="Save">
            <Check size={13} strokeWidth={2.2} />
          </button>
          <button className="item-action-btn" type="button" aria-label="Cancel rename" title="Cancel" onClick={() => setEditingChatRow(null)}>
            <X size={13} strokeWidth={2.2} />
          </button>
        </form>
      );
    }
    return (
      <div className={`chatgpt-chat-item ${isSelected ? 'selected-chat' : ''}`} key={rowKey}>
        <NavLink className="chat-item-link" to={`/app/chat/${chat.id}`} title={chat.title}>
          <MessageSquare size={14} strokeWidth={2} className="chat-item-icon" />
          <span className="truncate flex-1">{chat.title}</span>
        </NavLink>
        <ChatRowActions
          pinned={Boolean(chat.isPinned)}
          onTogglePin={() => toggleChatPin(chat.id)}
          onRename={() => {
            setRenameDraft(chat.title);
            setEditingChatRow(rowKey);
          }}
          onDelete={() => void handleDeleteChat(chat.id)}
        />
      </div>
    );
  };

  const toggleChatPin = (chatId: string) => {
    setPinnedChatIds(prev => {
      const updated = prev.includes(chatId) ? prev.filter(id => id !== chatId) : [...prev, chatId];
      if (user?.id) localStorage.setItem(userStorageKey(user.id, 'pinned_chats'), JSON.stringify(updated));
      return updated;
    });
  };

  const toggleProjectPin = async (projectId: string, currentPin: boolean) => {
    try {
      if (!user?.id) return;
      await projectService.update(projectId, { isPinned: !currentPin });
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : 'Could not update pin.');
    }
  };

  const toggleSidebar = () => {
    if (isMobile) {
      setSidebarOpen(prev => !prev);
    } else {
      setDesktopCollapsed(prev => !prev);
    }
  };

  const saveSidebarWidth = (width: number) => {
    if (!user?.id) return;
    try {
      localStorage.setItem(userStorageKey(user.id, 'sidebar_width'), String(width));
    } catch {
      // Resizing remains available when browser storage is disabled.
    }
  };

  const handleSidebarResizeStart = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || sidebarResizeStart.current) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    sidebarResizeStart.current = { pointerId: event.pointerId, pointerX: event.clientX, width: sidebarWidth };
    setIsResizingSidebar(true);
    event.preventDefault();
  };

  const handleSidebarResizeMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const start = sidebarResizeStart.current;
    if (!start || start.pointerId !== event.pointerId) return;
    setSidebarWidth(clampSidebarWidth(start.width + event.clientX - start.pointerX));
  };

  const handleSidebarResizeEnd = (event: React.PointerEvent<HTMLDivElement>) => {
    const start = sidebarResizeStart.current;
    if (!start || start.pointerId !== event.pointerId) return;
    sidebarResizeStart.current = null;
    const width = event.type === 'pointerup'
      ? clampSidebarWidth(start.width + event.clientX - start.pointerX)
      : start.width;
    setSidebarWidth(width);
    setIsResizingSidebar(false);
    if (event.type === 'pointerup') saveSidebarWidth(width);
  };

  const handleSidebarResizeKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    let nextWidth: number | null = null;
    if (event.key === 'ArrowLeft') nextWidth = sidebarWidth - SIDEBAR_KEYBOARD_STEP;
    if (event.key === 'ArrowRight') nextWidth = sidebarWidth + SIDEBAR_KEYBOARD_STEP;
    if (event.key === 'Home') nextWidth = MIN_SIDEBAR_WIDTH;
    if (event.key === 'End') nextWidth = MAX_SIDEBAR_WIDTH;
    if (nextWidth === null) return;
    event.preventDefault();
    const width = clampSidebarWidth(nextWidth);
    setSidebarWidth(width);
    saveSidebarWidth(width);
  };

  const userInitial = user?.name ? user.name.charAt(0).toUpperCase() : 'C';
  const compactBrand = (isMobile ? !sidebarOpen : desktopCollapsed)
    ? <BrandMark />
    : null;

  return (
    <div
      className={`app-shell ${desktopCollapsed && !isMobile ? 'desktop-collapsed' : ''} ${isResizingSidebar ? 'sidebar-resizing' : ''}`}
      style={{ '--sidebar-width': `${sidebarWidth}px` } as React.CSSProperties}
    >
      {isMobile && sidebarOpen && (
        <button
          className="sidebar-backdrop"
          type="button"
          aria-label="Close sidebar"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {/* ChatGPT-Style Sidebar */}
      <aside id="workspace-sidebar" className={`app-sidebar ${sidebarOpen ? 'app-sidebar-open' : ''}`} aria-label="Workspace sidebar">
        {/* Top Header Row with Logo & Collapse Toggle */}
        <div className="sidebar-top-header">
          <BrandLogo to={postSignInPath(user)} />
          <div className="flex items-center gap-1 ml-auto">
            {isMobile ? (
              <button
                className="sidebar-icon-btn"
                type="button"
                aria-label="Close sidebar"
                onClick={() => setSidebarOpen(false)}
              >
                <X size={18} strokeWidth={2.2} />
              </button>
            ) : (
              <button
                className="sidebar-icon-btn"
                type="button"
                aria-label="Collapse sidebar"
                title="Close sidebar"
                onClick={toggleSidebar}
              >
                <PanelLeftClose size={18} strokeWidth={2.2} />
              </button>
            )}
          </div>
        </div>

        {/* Prominent ChatGPT-Style "New Chat" Button */}
        <button
          className="chatgpt-new-chat-btn"
          type="button"
          onClick={handleNewChat}
          title="New chat (⌘K)"
        >
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-6 h-6 rounded-lg bg-orange-500/10 dark:bg-orange-500/20 text-accent-text flex items-center justify-center shrink-0">
              <Plus size={16} strokeWidth={2.6} />
            </div>
            <span className="font-bold text-sm text-ink truncate">New chat</span>
          </div>
          <span className="chatgpt-kbd">⌘K</span>
        </button>

        {/* ChatGPT Minimalist Search Bar */}
        <label className="chatgpt-search-bar">
          <Search size={15} strokeWidth={2.2} className="text-secondary shrink-0" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search chats..."
            aria-label="Search chats"
          />
          {query ? (
            <button
              type="button"
              onClick={() => setQuery('')}
              className="text-secondary hover:text-secondary dark:hover:text-ink p-0.5"
            >
              <X size={12} />
            </button>
          ) : (
            <kbd className="chatgpt-kbd-slash">/</kbd>
          )}
        </label>

        {actionError && <p className="sidebar-error" role="alert">{actionError}</p>}

        {/* Chat History Section */}
        <div className="sidebar-history-area">
          {/* Pinned Section */}
          {(pinnedChats.length > 0 || pinnedProjects.length > 0) && (
            <div className="sidebar-group">
              <span className="sidebar-group-title flex items-center gap-1.5">
                <Pin size={11} strokeWidth={2.4} className="text-accent-text" />
                <span>Pinned</span>
              </span>
              {pinnedChats.map((chat) => renderChatRow(chat, 'pinned-'))}
              {pinnedProjects.map((project) => (
                <div className="chatgpt-chat-item" key={`pinned-proj-${project.id}`}>
                  <NavLink
                    className="chat-item-link"
                    to={`/app/projects/${project.id}`}
                    title={project.name}
                  >
                    <Folder size={14} strokeWidth={2} className="chat-item-icon text-accent-text" />
                    <span className="truncate flex-1">{project.name}</span>
                  </NavLink>
                  <div className="chat-item-actions">
                    <button
                      className="item-action-btn"
                      type="button"
                      aria-label="Unpin project"
                      title="Unpin project"
                      onClick={() => toggleProjectPin(project.id, project.isPinned)}
                    >
                      <PinOff size={13} strokeWidth={2} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <details
            className="sidebar-chats"
            open={chatHistoryOpen}
            onToggle={(event) => {
              const open = event.currentTarget.open;
              setChatHistoryOpen(open);
              try {
                if (user?.id) localStorage.setItem(userStorageKey(user.id, 'chat_history_expanded'), String(open));
              } catch {
                // Keep the dropdown usable when browser storage is unavailable.
              }
            }}
          >
            <summary className="sidebar-group-title sidebar-chats-toggle" aria-controls="sidebar-chat-list">
              <span>Chats</span>
              <ChevronDown size={14} strokeWidth={2.2} aria-hidden="true" />
            </summary>
            <div id="sidebar-chat-list">
              {/* Grouped Chats (Today, Yesterday, Earlier) */}
              {groupedChats.map(({ group, chats: items }) => (
                <div className="sidebar-group" key={group}>
                  <span className="sidebar-group-title">{group}</span>
                  {items.map((chat) => renderChatRow(chat))}
                </div>
              ))}

              {!chatsLoading && groupedChats.length === 0 && pinnedChats.length === 0 && (
                <div className="sidebar-empty-state">
                  <p>{normalizedQuery ? 'No matching conversations.' : 'Previous chats will appear here.'}</p>
                </div>
              )}
            </div>
          </details>

          {/* Projects Section */}
          <div className="sidebar-group mt-3">
            <div className="flex items-center justify-between gap-2 px-2 py-1">
              <button
                type="button"
                className="sidebar-group-title sidebar-chats-toggle flex-1 !p-0"
                aria-expanded={projectsOpen}
                aria-controls="sidebar-project-list"
                onClick={() => {
                  const open = !projectsOpen;
                  setProjectsOpen(open);
                  try {
                    if (user?.id) localStorage.setItem(userStorageKey(user.id, 'projects_expanded'), String(open));
                  } catch {
                    // Keep the dropdown usable when browser storage is unavailable.
                  }
                }}
              >
                <span>Projects</span>
                <ChevronDown size={14} strokeWidth={2.2} aria-hidden="true" />
              </button>
              <button
                type="button"
                className="text-secondary hover:text-ink p-1 rounded hover:bg-hover/60 dark:hover:bg-hover transition cursor-pointer"
                aria-label="Create a project"
                title="Create a project"
                onClick={() => setProjectModalOpen(true)}
              >
                <FolderPlus size={14} strokeWidth={2.2} />
              </button>
            </div>

            <div id="sidebar-project-list" hidden={!projectsOpen}>
              {filteredProjects.map((project) => (
                <div className="chatgpt-chat-item" key={project.id}>
                  <NavLink
                    className="chat-item-link"
                    to={`/app/projects/${project.id}`}
                    title={project.name}
                  >
                    <Folder size={14} strokeWidth={2} className="chat-item-icon text-accent-text" />
                    <span className="truncate flex-1">{project.name}</span>
                  </NavLink>
                  <div className="chat-item-actions">
                    <button
                      className="item-action-btn"
                      type="button"
                      aria-label={project.isPinned ? 'Unpin project' : 'Pin project'}
                      title={project.isPinned ? 'Unpin project' : 'Pin project'}
                      onClick={() => toggleProjectPin(project.id, project.isPinned)}
                    >
                      {project.isPinned ? <PinOff size={13} strokeWidth={2} /> : <Pin size={13} strokeWidth={2} />}
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>

        {/* Sidebar shortcuts and user profile */}
        <div className="sidebar-bottom-section">
          {isOrgAdmin(user) && (
            <NavLink
              to={ORG_ADMIN_PATH}
              className="chatgpt-bottom-row-btn"
              title="Manage members, activity and organisation settings"
            >
              <LayoutDashboard size={16} strokeWidth={2.2} className="text-accent-text shrink-0" />
              <span className="font-bold text-xs text-ink truncate">Admin Dashboard</span>
            </NavLink>
          )}

          {isOrgUser(user) && !isOrgAdmin(user) && (
            <NavLink
              to={ORG_HUB_PATH}
              end
              className={({ isActive }) => `chatgpt-bottom-row-btn ${isActive ? 'active-bottom-btn' : ''}`}
              title="Your organisation's shared SAP BRIM answers"
            >
              <Building2 size={16} strokeWidth={2.2} className="text-accent-text shrink-0" />
              <span className="font-bold text-xs text-ink truncate">Knowledge Hub</span>
            </NavLink>
          )}

          {/* Admin Dashboard link - strictly restricted to Super Admin */}
          {user?.is_admin && (
            <NavLink
              to="/admin"
              className={({ isActive }) =>
                `chatgpt-bottom-row-btn ${isActive ? 'active-bottom-btn' : ''} text-ink border border-divider`
              }
              title="Super Admin Knowledge Base & Document Manager"
            >
              <ShieldCheck size={16} strokeWidth={2.2} className="shrink-0" />
              <span className="font-bold text-xs truncate">
                Admin Dashboard
              </span>
            </NavLink>
          )}

          {/* User Profile Card */}
          <div className="relative mt-1" ref={profileMenuRef}>
            <button
              className="chatgpt-profile-btn"
              type="button"
              onClick={() => setMenuOpen(!menuOpen)}
              aria-expanded={menuOpen}
            >
              <span className="chatgpt-avatar shrink-0">
                {user?.avatar ? <img src={user.avatar} alt="" /> : userInitial}
              </span>
              <div className="flex flex-col text-left min-w-0 flex-1 leading-tight">
                <strong className="font-bold text-xs text-ink truncate">
                  {user?.name || 'SAP Consultant'}
                </strong>
                <small className="text-[10px] font-semibold text-secondary truncate">
                  {user?.email || 'Enterprise AI User'}
                </small>
              </div>
              <ChevronDown size={14} strokeWidth={2.2} className="text-secondary shrink-0" />
            </button>

            {menuOpen && (
              <div className="chatgpt-profile-menu">
                <NavLink to="/app/profile" onClick={() => setMenuOpen(false)}>
                  <UserRound size={15} strokeWidth={2} />
                  <span className="font-semibold text-xs">Your Profile</span>
                </NavLink>
                {isOrgUser(user) && !isOrgAdmin(user) && (
                  <NavLink to={ORG_HUB_PATH} end onClick={() => setMenuOpen(false)}>
                    <Building2 size={15} strokeWidth={2} />
                    <span className="font-semibold text-xs">Knowledge Hub</span>
                  </NavLink>
                )}
                {user?.is_admin && (
                  <NavLink to="/admin" onClick={() => setMenuOpen(false)} className="text-warning font-bold">
                    <ShieldCheck size={15} strokeWidth={2} />
                    <span className="font-semibold text-xs">Admin Dashboard</span>
                  </NavLink>
                )}
                <NavLink to="/app/settings" onClick={() => setMenuOpen(false)}>
                  <Settings size={15} strokeWidth={2} />
                  <span className="font-semibold text-xs">Settings & Theme</span>
                </NavLink>
                <div className="h-px bg-hover dark:bg-panel my-1" />
                <button type="button" onClick={handleLogout} className="text-error">
                  <LogOut size={15} strokeWidth={2} />
                  <span className="font-semibold text-xs">Sign out</span>
                </button>
              </div>
            )}
          </div>

        </div>
        <div
          className="sidebar-resize-handle"
          role="separator"
          aria-label="Resize chat sidebar"
          aria-controls="workspace-sidebar"
          aria-orientation="vertical"
          aria-valuemin={MIN_SIDEBAR_WIDTH}
          aria-valuemax={MAX_SIDEBAR_WIDTH}
          aria-valuenow={sidebarWidth}
          tabIndex={0}
          onPointerDown={handleSidebarResizeStart}
          onPointerMove={handleSidebarResizeMove}
          onPointerUp={handleSidebarResizeEnd}
          onPointerCancel={handleSidebarResizeEnd}
          onLostPointerCapture={handleSidebarResizeEnd}
          onKeyDown={handleSidebarResizeKeyDown}
        />
      </aside>

      {/* Main Container */}
      <main className={`app-main ${isConversation ? 'app-main-chat' : 'app-main-page'}`}>
        {isConversation ? (
          <header className="chatgpt-topbar">
            <div className="flex items-center gap-2">
              {/* Only show the open sidebar toggle when sidebar is collapsed on desktop, or when on mobile */}
              {(desktopCollapsed || isMobile) && (
                <button
                  className="chatgpt-topbar-toggle-btn"
                  type="button"
                  aria-label="Open sidebar"
                  title="Open sidebar"
                  onClick={toggleSidebar}
                >
                  <PanelLeft size={18} strokeWidth={2.2} />
                </button>
              )}
              {compactBrand}

              {/* Seamless Model / Assistant Title (ChatGPT style, no frozen bar) */}
              <div className="flex items-center gap-2 px-2 py-1 rounded-xl hover:bg-hover/5 transition cursor-default select-none">
                <span className="text-sm font-bold text-ink tracking-tight">
                  {BRAND_NAME}
                </span>
                <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-orange-500/10 dark:bg-orange-500/20 text-accent-text border border-orange-500/25 uppercase tracking-wide">
                  Enterprise AI
                </span>
              </div>
            </div>

            {/* Right side New chat button */}
            <div className="ml-auto flex items-center gap-2">
              <button
                className="chatgpt-topbar-new-chat-btn"
                type="button"
                onClick={handleNewChat}
                title="New chat (⌘K)"
              >
                <Plus size={15} strokeWidth={2.6} className="text-accent-text" />
                <span className="hidden sm:inline font-bold text-xs">New chat</span>
              </button>
            </div>
          </header>
        ) : (
          <header className="app-topbar">
            <div className="app-topbar-left">
              <button
                className={`icon-button ${desktopCollapsed ? 'inline-flex' : 'app-mobile-menu'}`}
                type="button"
                aria-label="Toggle sidebar"
                title={desktopCollapsed ? 'Open sidebar' : 'Toggle sidebar'}
                onClick={toggleSidebar}
              >
                <PanelLeft size={19} strokeWidth={2.2} />
              </button>
              {compactBrand}
              <div className="app-breadcrumb">
                <strong className="font-bold text-sm text-ink">
                  {location.pathname === ORG_HUB_PATH
                    ? 'Knowledge Hub'
                    : location.pathname.split('/').pop()?.replace(/^\w/, (c) => c.toUpperCase()) || 'Workspace'}
                </strong>
              </div>
            </div>
            <div className="app-top-actions">
              <button className="top-new-chat font-bold text-xs" type="button" onClick={handleNewChat}>
                <Plus size={14} strokeWidth={2.4} />
                New chat
              </button>
            </div>
          </header>
        )}

        {/* Pages load lazily (App.tsx); the sidebar and header stay while one downloads. */}
        <Suspense fallback={null}>
          <Outlet />
        </Suspense>
      </main>

      {projectModalOpen && (
        <ProjectModal
          error={actionError}
          onClose={() => {
            setProjectModalOpen(false);
            setActionError(null);
          }}
          onSave={handleCreateProject}
        />
      )}
    </div>
  );
};

/** The chats this account pinned in this browser; none when signed out or unreadable. */
const readPinnedChats = (userId?: string): string[] => {
  if (!userId) return [];
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(userStorageKey(userId, 'pinned_chats')) || '[]');
    return Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === 'string') : [];
  } catch {
    return [];
  }
};

export const AppLayout: React.FC = () => {
  const { user } = useAuth();
  const hub = useMatch(ORG_HUB_PATH);
  const admin = useMatch(`${ORG_ADMIN_PATH}/:section?`);
  if (isOrgAdmin(user) && (hub || admin)) {
    return <OrgConsoleLayout key={user?.id} />;
  }
  // Remount the workspace and its routes when accounts change, discarding the
  // previous account's in-memory projects, pins and pending chat-list results.
  return <AccountWorkspace key={user?.id ?? 'signed-out'} />;
};
