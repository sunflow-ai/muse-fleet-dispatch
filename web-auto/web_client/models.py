from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any


@dataclass
class Message:
    """单条聊天消息结构，支持文本、交互选项、图片与文件附件"""
    id: str
    role: str  # 'assistant' | 'user' | 'system'
    text: str
    buttons: List[str] = field(default_factory=list)
    images: List[Dict[str, str]] = field(default_factory=list)  # [{"src": ..., "alt": ..., "local_path": ...}]
    files: List[Dict[str, str]] = field(default_factory=list)   # [{"name": ..., "url": ..., "size": ..., "local_path": ...}]
    timestamp: Optional[str] = None
    client_msg_id: Optional[str] = None
    delivery: Optional[str] = None  # "failed"：页面显示「未确认送达」

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "id": self.id,
            "role": self.role,
            "text": self.text,
            "buttons": self.buttons,
            "images": self.images,
            "files": self.files,
            "timestamp": self.timestamp,
        }
        if self.client_msg_id:
            d["client_msg_id"] = self.client_msg_id
        if self.delivery:
            d["delivery"] = self.delivery
        return d


@dataclass
class SidebarStatus:
    """右侧状态栏/设备信息"""
    machine_name: str
    connected: bool
    scheduled_tasks: List[str] = field(default_factory=list)
    recent_activities: List[Dict[str, str]] = field(default_factory=list)
    raw_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "machine_name": self.machine_name,
            "connected": self.connected,
            "scheduled_tasks": self.scheduled_tasks,
            "recent_activities": self.recent_activities,
            "raw_text": self.raw_text,
        }


@dataclass
class PermissionCard:
    """权限卡片/需要人工确认的决策项"""
    id: str
    title: str
    description: str
    options: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "options": self.options,
        }


@dataclass
class SessionState:
    """当前会话与登录状态"""
    logged_in: bool
    has_input: bool
    url: str
    title: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "logged_in": self.logged_in,
            "has_input": self.has_input,
            "url": self.url,
            "title": self.title,
        }
