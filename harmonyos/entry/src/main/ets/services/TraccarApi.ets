import { http } from '@kit.NetworkKit';
import { BusinessError } from '@kit.BasicServicesKit';
import {
  encodeBase64,
  FamilyMember,
  FetchMembersResult,
  formatRelativeTime,
  MEMBER_COLORS,
  TraccarDevice,
  TraccarPosition
} from '../model/FamilyModels';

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
  batt: number
): Promise<boolean> {
  const base = normalizeServerUrl(gpsUrl);
  if (!isValidHttpUrl(base)) {
    throw new Error('请先填写正确的 5055 上报地址');
  }
  const url = `${base}/?id=${encodeURIComponent(deviceId.trim())}&lat=${lat}&lon=${lon}&batt=${batt}`;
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
