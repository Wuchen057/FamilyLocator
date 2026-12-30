import { http } from '@kit.NetworkKit';
import { BusinessError } from '@kit.BasicServicesKit';
import {
  DeviceCommandResult,
  encodeBase64,
  FamilyMember,
  FetchMembersResult,
  formatRelativeTime,
  HarmonyUpdateInfo,
  LocateBatchResult,
  LocateTargetStatus,
  MEMBER_COLORS,
  TraccarDevice,
  TraccarPosition
} from '../model/FamilyModels';

interface HarmonyReleaseRaw {
  versionName?: string;
  changelog?: string;
}

interface AppVersionRootRaw {
  ok?: boolean;
  harmony?: HarmonyReleaseRaw;
}

interface LocateBatchRaw {
  ok?: boolean;
  batchId?: string;
  done?: boolean;
  completedCount?: number;
  totalCount?: number;
  targets?: Array<LocateTargetStatus>;
  message?: string;
}

interface DeviceCommandRaw {
  hasCommand?: boolean;
  action?: string;
  requestId?: string;
  requestedBy?: string;
}

interface LocateRequestPayload {
  deviceId?: number;
  all?: boolean;
  excludeUniqueId?: string;
}

function extractTokenFromGpsUrl(gpsUrl: string): string {
  const clean = normalizeServerUrl(gpsUrl);
  const idx = clean.indexOf('/r/');
  if (idx >= 0) {
    const part = clean.substring(idx + 3);
    if (part.length > 0 && part.indexOf('/') < 0) {
      return part;
    }
  }
  return '';
}

export function normalizeServerUrl(raw: string): string {
  const trimmed = raw.trim().replace(/\/+$/, '');
  if (trimmed.length === 0) {
    return '';
  }
  if (trimmed.startsWith('http://') || trimmed.startsWith('https://')) {
    return trimmed;
  }
  return `http://${trimmed}`;
}

export function isValidHttpUrl(url: string): boolean {
  return url.startsWith('http://') || url.startsWith('https://');
}

async function traccarGetJson(url: string, email: string, password: string): Promise<string> {
  const auth = encodeBase64(`${email}:${password}`);
  const req = http.createHttp();
  try {
    const res = await req.request(url, {
      method: http.RequestMethod.GET,
      header: {
        'Authorization': `Basic ${auth}`,
        'Accept': 'application/json'
      },
      connectTimeout: 10000,
      readTimeout: 10000
    });
    if (res.responseCode === 401) {
      throw new Error('账号或密码错误（401）');
    }
    if (res.responseCode !== 200) {
      throw new Error(`服务器返回 HTTP ${res.responseCode}`);
    }
    return typeof res.result === 'string' ? res.result : JSON.stringify(res.result);
  } finally {
    req.destroy();
  }
}

export async function fetchFamilyMembers(
  webUrl: string,
  email: string,
  password: string
): Promise<FetchMembersResult> {
  const base = normalizeServerUrl(webUrl);
  if (!isValidHttpUrl(base)) {
    return { ok: false, members: [], message: '请先填写 8082 服务器地址' };
  }
  if (email.trim().length === 0 || password.length === 0) {
    return { ok: false, members: [], message: '请先填写 Traccar 登录邮箱和密码' };
  }
  try {
    const devicesRaw = await traccarGetJson(`${base}/api/devices`, email.trim(), password);
    const positionsRaw = await traccarGetJson(`${base}/api/positions`, email.trim(), password);

    const devices: Array<TraccarDevice> = JSON.parse(devicesRaw) as Array<TraccarDevice>;
    const positions: Array<TraccarPosition> = JSON.parse(positionsRaw) as Array<TraccarPosition>;

    const posMap = new Map<number, TraccarPosition>();
    for (let i = 0; i < positions.length; i++) {
      posMap.set(positions[i].deviceId, positions[i]);
    }

    const members: Array<FamilyMember> = [];
    for (let i = 0; i < devices.length; i++) {
      const dev = devices[i];
      const pos = posMap.get(dev.id);
      const batt = pos && pos.attributes && typeof pos.attributes.batteryLevel === 'number'
        ? pos.attributes.batteryLevel
        : -1;
      // Traccar speed 单位为节（knots），1 节 = 1.852 km/h
      const speedKmh = pos && typeof pos.speed === 'number' ? pos.speed * 1.852 : 0;
      const timeSource = (pos && (pos.fixTime || pos.deviceTime)) || dev.lastUpdate;

      members.push({
        id: dev.id,
        uniqueId: dev.uniqueId,
        name: dev.name,
        online: dev.status === 'online',
        commandOnline: dev.commandOnline === true,
        lat: pos ? pos.latitude : 0,
        lon: pos ? pos.longitude : 0,
        battery: batt,
        speedKmh: speedKmh,
        timeText: formatRelativeTime(timeSource),
        color: MEMBER_COLORS[i % MEMBER_COLORS.length]
      });
    }
    return { ok: true, members: members, message: `已同步 ${members.length} 台家人设备` };
  } catch (err) {
    const e = err as BusinessError;
    return { ok: false, members: [], message: e.message || '网络请求失败' };
  }
}

export async function reportLocationToTraccar(
  gpsUrl: string,
  deviceId: string,
  lat: number,
  lon: number,
  batt: number,
  speedKnots: number = 0
): Promise<boolean> {
  const base = normalizeServerUrl(gpsUrl);
  if (!isValidHttpUrl(base)) {
    throw new Error('请先填写正确的 5055 上报地址');
  }
  const safeSpeed = speedKnots > 0 ? speedKnots.toFixed(2) : '0.00';
  const url = `${base}/?id=${encodeURIComponent(deviceId.trim())}&lat=${lat}&lon=${lon}&batt=${batt}&speed=${safeSpeed}`;
  const req = http.createHttp();
  try {
    const res = await req.request(url, {
      method: http.RequestMethod.GET,
      connectTimeout: 10000,
      readTimeout: 10000
    });
    if (res.responseCode !== 200) {
      throw new Error(`服务器返回异常: HTTP ${res.responseCode}`);
    }
    return true;
  } finally {
    req.destroy();
  }
}

function parseLocateBatch(rawText: string): LocateBatchResult {
  const parsed: LocateBatchRaw = JSON.parse(rawText) as LocateBatchRaw;
  const targets: Array<LocateTargetStatus> = Array.isArray(parsed.targets) ? parsed.targets : [];
  return {
    ok: parsed.ok === true,
    batchId: parsed.batchId || '',
    done: parsed.done === true,
    completedCount: typeof parsed.completedCount === 'number' ? parsed.completedCount : 0,
    totalCount: typeof parsed.totalCount === 'number' ? parsed.totalCount : targets.length,
    targets: targets,
    message: parsed.message || ''
  };
}

export async function requestFamilyLocate(
  webUrl: string,
  email: string,
  password: string,
  targetDeviceId?: number,
  excludeUniqueId?: string
): Promise<LocateBatchResult> {
  const base = normalizeServerUrl(webUrl);
  if (!isValidHttpUrl(base) || email.trim().length === 0 || password.length === 0) {
    return {
      ok: false,
      batchId: '',
      done: true,
      completedCount: 0,
      totalCount: 0,
      targets: [],
      message: '请先在「设置」配置服务器与账号'
    };
  }

  const payload: LocateRequestPayload = {};
  if (typeof targetDeviceId === 'number' && targetDeviceId >= 0) {
    payload.deviceId = targetDeviceId;
  } else {
    payload.all = true;
    if (excludeUniqueId && excludeUniqueId.trim().length > 0) {
      payload.excludeUniqueId = excludeUniqueId.trim();
    }
  }

  const auth = encodeBase64(`${email.trim()}:${password}`);
  const req = http.createHttp();
  try {
    const res = await req.request(`${base}/api/commands/locate`, {
      method: http.RequestMethod.POST,
      header: {
        'Authorization': `Basic ${auth}`,
        'Accept': 'application/json',
        'Content-Type': 'application/json; charset=utf-8'
      },
      extraData: JSON.stringify(payload),
      connectTimeout: 10000,
      readTimeout: 10000
    });
    const text = typeof res.result === 'string' ? res.result : JSON.stringify(res.result);
    if (res.responseCode === 200) {
      return parseLocateBatch(text);
    }
    if (res.responseCode === 404) {
      return {
        ok: false, batchId: '', done: true, completedCount: 0, totalCount: 0, targets: [],
        message: '服务端版本较旧，请先更新小米9服务端'
      };
    }
    if (res.responseCode === 403) {
      return {
        ok: false, batchId: '', done: true, completedCount: 0, totalCount: 0, targets: [],
        message: '无权向该设备发起定位请求'
      };
    }
    return {
      ok: false, batchId: '', done: true, completedCount: 0, totalCount: 0, targets: [],
      message: `请求失败 HTTP ${res.responseCode}`
    };
  } catch (err) {
    const e = err as BusinessError;
    return {
      ok: false, batchId: '', done: true, completedCount: 0, totalCount: 0, targets: [],
      message: e.message || '网络请求失败'
    };
  } finally {
    req.destroy();
  }
}

export async function fetchLocateStatus(
  webUrl: string,
  email: string,
  password: string,
  batchId: string
): Promise<LocateBatchResult> {
  const base = normalizeServerUrl(webUrl);
  if (!isValidHttpUrl(base) || batchId.length === 0) {
    return {
      ok: false, batchId: '', done: true, completedCount: 0, totalCount: 0, targets: [],
      message: '无效的批次'
    };
  }
  try {
    const raw = await traccarGetJson(
      `${base}/api/commands/status?batchId=${encodeURIComponent(batchId)}`,
      email.trim(),
      password
    );
    return parseLocateBatch(raw);
  } catch (err) {
    const e = err as BusinessError;
    return {
      ok: false, batchId: '', done: true, completedCount: 0, totalCount: 0, targets: [],
      message: e.message || '查询状态失败'
    };
  }
}

export async function pollDeviceCommand(
  webUrl: string,
  email: string,
  password: string,
  gpsUrl: string,
  deviceId: string,
  waitSec: number = 25
): Promise<DeviceCommandResult> {
  const base = normalizeServerUrl(webUrl);
  if (!isValidHttpUrl(base) || deviceId.trim().length === 0) {
    return { hasCommand: false, action: '', requestId: '', requestedBy: '', error: '未配置服务器地址' };
  }
  const token = extractTokenFromGpsUrl(gpsUrl);
  const tokenPart = token.length > 0 ? `&token=${encodeURIComponent(token)}` : '';
  const url = `${base}/api/device/command?id=${encodeURIComponent(deviceId.trim())}&wait=${waitSec}${tokenPart}`;

  const headers: Record<string, string> = { 'Accept': 'application/json' };
  if (email.trim().length > 0 && password.length > 0) {
    headers['Authorization'] = `Basic ${encodeBase64(`${email.trim()}:${password}`)}`;
  }

  const req = http.createHttp();
  try {
    const res = await req.request(url, {
      method: http.RequestMethod.GET,
      header: headers,
      connectTimeout: 10000,
      readTimeout: (waitSec + 12) * 1000
    });
    if (res.responseCode === 200) {
      const text = typeof res.result === 'string' ? res.result : JSON.stringify(res.result);
      const obj: DeviceCommandRaw = JSON.parse(text) as DeviceCommandRaw;
      return {
        hasCommand: obj.hasCommand === true,
        action: obj.action || '',
        requestId: obj.requestId || '',
        requestedBy: obj.requestedBy || '',
        error: ''
      };
    }
    return { hasCommand: false, action: '', requestId: '', requestedBy: '', error: `HTTP ${res.responseCode}` };
  } catch (err) {
    const e = err as BusinessError;
    return { hasCommand: false, action: '', requestId: '', requestedBy: '', error: e.message || 'poll error' };
  } finally {
    req.destroy();
  }
}

export async function checkHarmonyUpdate(
  webUrl: string,
  email: string,
  password: string
): Promise<HarmonyUpdateInfo> {
  const base = normalizeServerUrl(webUrl);
  if (!isValidHttpUrl(base) || email.trim().length === 0 || password.length === 0) {
    return { ok: false, latestVersion: '', changelog: '', message: '请先填写并保存服务器与账号' };
  }
  try {
    const raw = await traccarGetJson(`${base}/api/app/version`, email.trim(), password);
    const root: AppVersionRootRaw = JSON.parse(raw) as AppVersionRootRaw;
    const hm = root.harmony;
    return {
      ok: true,
      latestVersion: hm && hm.versionName ? hm.versionName.trim() : '',
      changelog: hm && hm.changelog ? hm.changelog.trim() : '',
      message: ''
    };
  } catch (err) {
    const e = err as BusinessError;
    return { ok: false, latestVersion: '', changelog: '', message: e.message || '检查更新失败' };
  }
}
