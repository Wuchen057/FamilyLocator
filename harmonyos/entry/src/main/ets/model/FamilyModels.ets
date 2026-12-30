export type MapProviderId = 'amap_vec' | 'amap_sat' | 'baidu_vec' | 'baidu_sat';

export interface MapProviderOption {
  id: MapProviderId;
  title: string;
  subtitle: string;
  tag: string;
}

export const MAP_PROVIDERS: Array<MapProviderOption> = [
  { id: 'amap_vec', title: '高德标准地图', subtitle: '中文路网清晰，国内推荐', tag: '高德' },
  { id: 'amap_sat', title: '高德卫星地图', subtitle: '高清航拍 + 路名叠加', tag: '高德' },
  { id: 'baidu_vec', title: '百度标准地图', subtitle: '视网膜高清，地标丰富', tag: '百度' },
  { id: 'baidu_sat', title: '百度卫星地图', subtitle: '卫星实景 + 道路标注', tag: '百度' }
];

export const MEMBER_COLORS: Array<string> = [
  '#0A59F7', // 华为蓝
  '#FF5A5F', // 珊瑚红
  '#10B981', // 翡翠绿
  '#8B5CF6', // 丁香紫
  '#F59E0B'  // 琥珀橙
];

export interface TraccarDevice {
  id: number;
  name: string;
  uniqueId: string;
  status: string;
  commandOnline?: boolean;
  lastUpdate?: string;
}

export interface TraccarPositionAttr {
  batteryLevel?: number;
}

export interface TraccarPosition {
  id: number;
  deviceId: number;
  latitude: number;
  longitude: number;
  speed: number;
  fixTime?: string;
  deviceTime?: string;
  attributes?: TraccarPositionAttr;
}

export interface FamilyMember {
  id: number;
  uniqueId: string;
  name: string;
  online: boolean;
  commandOnline: boolean;
  lat: number;
  lon: number;
  battery: number;
  speedKmh: number;
  timeText: string;
  color: string;
}

export interface FetchMembersResult {
  ok: boolean;
  members: Array<FamilyMember>;
  message: string;
}

export interface LocateTargetStatus {
  deviceId: number;
  uniqueId: string;
  name: string;
  status: string;
  listenerOnline: boolean;
}

export interface LocateBatchResult {
  ok: boolean;
  batchId: string;
  done: boolean;
  completedCount: number;
  totalCount: number;
  targets: Array<LocateTargetStatus>;
  message: string;
}

export interface DeviceCommandResult {
  hasCommand: boolean;
  action: string;
  requestId: string;
  requestedBy: string;
  error: string;
}

export interface HarmonyUpdateInfo {
  ok: boolean;
  latestVersion: string;
  changelog: string;
  message: string;
}

export function getProviderTitle(id: MapProviderId): string {
  for (let i = 0; i < MAP_PROVIDERS.length; i++) {
    if (MAP_PROVIDERS[i].id === id) {
      return MAP_PROVIDERS[i].title;
    }
  }
  return '高德标准地图';
}

export function formatRelativeTime(isoStr?: string): string {
  if (!isoStr || isoStr.length === 0) {
    return '暂无记录';
  }
  const ts = Date.parse(isoStr);
  if (isNaN(ts)) {
    return '刚刚';
  }
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) {
    return '刚刚';
  }
  if (diffSec < 3600) {
    return `${Math.floor(diffSec / 60)}分钟前`;
  }
  if (diffSec < 86400) {
    return `${Math.floor(diffSec / 3600)}小时前`;
  }
  return `${Math.floor(diffSec / 86400)}天前`;
}

// 纯 ArkTS UTF-8 Base64 编码，用于 Traccar HTTP Basic Auth
export function encodeBase64(input: string): string {
  const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  const bytes: Array<number> = [];
  for (let i = 0; i < input.length; i++) {
    const code = input.charCodeAt(i);
    if (code < 0x80) {
      bytes.push(code);
    } else if (code < 0x800) {
      bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
    } else {
      bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f));
    }
  }
  let output = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const b1 = bytes[i];
    const hasB2 = i + 1 < bytes.length;
    const hasB3 = i + 2 < bytes.length;
    const b2 = hasB2 ? bytes[i + 1] : 0;
    const b3 = hasB3 ? bytes[i + 2] : 0;
    const triplet = (b1 << 16) | (b2 << 8) | b3;
    output += chars.charAt((triplet >> 18) & 0x3f);
    output += chars.charAt((triplet >> 12) & 0x3f);
    output += hasB2 ? chars.charAt((triplet >> 6) & 0x3f) : '=';
    output += hasB3 ? chars.charAt(triplet & 0x3f) : '=';
  }
  return output;
}
