import { geoLocationManager } from '@kit.LocationKit';
import { abilityAccessCtrl, common, Permissions, wantAgent } from '@kit.AbilityKit';
import { backgroundTaskManager } from '@kit.BackgroundTasksKit';
import { batteryInfo, BusinessError } from '@kit.BasicServicesKit';
import { webview } from '@kit.ArkWeb';
import { preferences } from '@kit.ArkData';
import {
  FamilyMember,
  getProviderTitle,
  MAP_PROVIDERS,
  MapProviderId,
  MapProviderOption
} from '../model/FamilyModels';
import {
  checkHarmonyUpdate,
  fetchFamilyMembers,
  fetchLocateStatus,
  isValidHttpUrl,
  normalizeServerUrl,
  pollDeviceCommand,
  reportLocationToTraccar,
  requestFamilyLocate
} from '../services/TraccarApi';

const PREF_NAME: string = 'family_locator_prefs';
const DEFAULT_DEVICE_ID: string = 'huawei01';
const DEFAULT_INTERVAL_SEC: string = '30';
const CURRENT_APP_VERSION: string = '2.3.1';

@Entry
@Component
struct Index {
  @State currentTab: number = 0;

  // 服务器与账号配置
  @State webUrl: string = '';
  @State gpsUrl: string = '';
  @State loginEmail: string = '';
  @State loginPassword: string = '';
  @State deviceId: string = DEFAULT_DEVICE_ID;
  @State intervalInput: string = DEFAULT_INTERVAL_SEC;

  // 地图状态
  @State mapProvider: MapProviderId = 'amap_vec';
  @State showProviderPicker: boolean = false;
  @State showAdminWebModal: boolean = false;
  @State members: Array<FamilyMember> = [];
  @State selectedMemberId: number = -1;
  @State syncStatus: string = '等待同步';
  @State isSyncing: boolean = false;
  @State isLocatingAll: boolean = false;
  @State locatingDeviceIds: Array<number> = [];
  @State locateProgressText: string = '';

  // 本机上报状态
  @State isRunning: boolean = false;
  @State autoStartTracking: boolean = true;
  @State reportStatus: string = '未开启定位守护';
  @State settingTip: string = '';
  @State versionCheckTip: string = '';
  @State isCheckingVersion: boolean = false;
  @State lastLat: string = '--';
  @State lastLon: string = '--';
  @State lastBatt: number = 0;
  @State lastTime: string = '--';
  @State sendCount: number = 0;

  private tabsController: TabsController = new TabsController();
  private mapWebController: webview.WebviewController = new webview.WebviewController();
  private adminWebController: webview.WebviewController = new webview.WebviewController();
  private dataPref: preferences.Preferences | null = null;
  private mapPageReady: boolean = false;
  private syncTimer: number = -1;
  private locateStatusTimer: number = -1;
  private hideProgressTimer: number = -1;
  private pollSessionSeq: number = 0;
  private onDemandLocating: boolean = false;
  private isStartingTracking: boolean = false;

  aboutToAppear(): void {
    this.lastBatt = batteryInfo.batterySOC;
    this.loadSavedSettings();
    this.startAutoSyncTimer();
  }

  aboutToDisappear(): void {
    if (this.syncTimer !== -1) {
      clearInterval(this.syncTimer);
      this.syncTimer = -1;
    }
    if (this.locateStatusTimer !== -1) {
      clearTimeout(this.locateStatusTimer);
      this.locateStatusTimer = -1;
    }
    if (this.hideProgressTimer !== -1) {
      clearTimeout(this.hideProgressTimer);
      this.hideProgressTimer = -1;
    }
  }

  private getUIAbilityContext(): common.UIAbilityContext {
    return this.getUIContext().getHostContext() as common.UIAbilityContext;
  }

  private loadSavedSettings(): void {
    try {
      const context = this.getUIAbilityContext();
      this.dataPref = preferences.getPreferencesSync(context, { name: PREF_NAME });
      this.webUrl = this.dataPref.getSync('webUrl', '') as string;
      this.gpsUrl = this.dataPref.getSync('gpsUrl', '') as string;
      this.loginEmail = this.dataPref.getSync('loginEmail', '') as string;
      this.loginPassword = this.dataPref.getSync('loginPassword', '') as string;
      this.deviceId = this.dataPref.getSync('deviceId', DEFAULT_DEVICE_ID) as string;
      this.intervalInput = this.dataPref.getSync('intervalSec', DEFAULT_INTERVAL_SEC) as string;

      const savedProvider = this.dataPref.getSync('mapProvider', 'amap_vec') as string;
      if (savedProvider === 'amap_vec' || savedProvider === 'amap_sat' ||
        savedProvider === 'baidu_vec' || savedProvider === 'baidu_sat') {
        this.mapProvider = savedProvider as MapProviderId;
      }
      this.autoStartTracking = this.dataPref.getSync('autoStartTracking', true) as boolean;

      if (this.hasValidApiConfig()) {
        this.syncMembers();
      } else {
        this.syncStatus = '请先在「设置」填写服务器与账号';
      }

      // 打开 App 后若已配置上报地址且启用了自动守护，即刻开启后台定位守护
      if (this.autoStartTracking && !this.isRunning && isValidHttpUrl(normalizeServerUrl(this.gpsUrl))) {
        this.startTracking();
      }
    } catch (err) {
      const e = err as BusinessError;
      this.settingTip = `读取配置失败: ${e.message}`;
    }
  }

  private hasValidApiConfig(): boolean {
    return isValidHttpUrl(normalizeServerUrl(this.webUrl)) &&
      this.loginEmail.trim().length > 0 &&
      this.loginPassword.length > 0;
  }

  private saveSettingsOnly(): void {
    const cleanWeb = normalizeServerUrl(this.webUrl);
    const cleanGps = normalizeServerUrl(this.gpsUrl);
    const cleanEmail = this.loginEmail.trim();
    const cleanId = this.deviceId.trim().length > 0 ? this.deviceId.trim() : DEFAULT_DEVICE_ID;
    const parsedInt = parseInt(this.intervalInput.trim(), 10);
    const safeInt = isNaN(parsedInt) || parsedInt < 10 ? '30' : parsedInt.toString();

    this.webUrl = cleanWeb;
    this.gpsUrl = cleanGps;
    this.loginEmail = cleanEmail;
    this.deviceId = cleanId;
    this.intervalInput = safeInt;

    try {
      if (!this.dataPref) {
        this.dataPref = preferences.getPreferencesSync(this.getUIAbilityContext(), { name: PREF_NAME });
      }
      this.dataPref.putSync('webUrl', cleanWeb);
      this.dataPref.putSync('gpsUrl', cleanGps);
      this.dataPref.putSync('loginEmail', cleanEmail);
      this.dataPref.putSync('loginPassword', this.loginPassword);
      this.dataPref.putSync('deviceId', cleanId);
      this.dataPref.putSync('intervalSec', safeInt);
      this.dataPref.putSync('mapProvider', this.mapProvider);
      this.dataPref.putSync('autoStartTracking', this.autoStartTracking);
      this.dataPref.flushSync();
    } catch (err) {
      const e = err as BusinessError;
      this.settingTip = `保存配置失败: ${e.message}`;
    }
  }

  private async saveAndTestConnection(): Promise<void> {
    this.saveSettingsOnly();
    this.settingTip = '正在测试连接 Traccar 服务器...';
    const res = await fetchFamilyMembers(this.webUrl, this.loginEmail, this.loginPassword);
    if (res.ok) {
      this.members = res.members;
      this.syncStatus = `${res.members.length} 台设备 · 刚刚同步`;
      this.settingTip = `连接成功！已发现 ${res.members.length} 台家人设备`;
      this.pushDevicesToMap();
      if (this.autoStartTracking && !this.isRunning && isValidHttpUrl(this.gpsUrl)) {
        this.startTracking();
      }
    } else {
      this.settingTip = `保存成功，但拉取设备失败：${res.message}`;
    }
  }

  private async checkServerVersion(): Promise<void> {
    if (this.isCheckingVersion) {
      return;
    }
    this.saveSettingsOnly();
    this.isCheckingVersion = true;
    this.versionCheckTip = '正在从家庭服务器检查最新版本...';
    const res = await checkHarmonyUpdate(this.webUrl, this.loginEmail, this.loginPassword);
    this.isCheckingVersion = false;
    if (!res.ok) {
      this.versionCheckTip = res.message;
      return;
    }
    if (res.latestVersion.length === 0 || res.latestVersion === CURRENT_APP_VERSION) {
      this.versionCheckTip = `当前已是最新版本（v${CURRENT_APP_VERSION}）`;
    } else {
      const logPart = res.changelog.length > 0 ? `\n更新说明：${res.changelog}` : '';
      this.versionCheckTip = `发现新版本 v${res.latestVersion}（当前 v${CURRENT_APP_VERSION}）${logPart}\n鸿蒙系统限制应用内侧载，请在电脑用 DevEco Studio 拉取最新代码覆盖编译安装。`;
    }
  }

  private selectMapProvider(provider: MapProviderId): void {
    this.mapProvider = provider;
    this.showProviderPicker = false;
    this.saveSettingsOnly();
    this.runMapJs(`window.setMapProvider('${provider}')`);
  }

  private runMapJs(script: string): void {
    if (!this.mapPageReady) {
      return;
    }
    try {
      this.mapWebController.runJavaScript(script);
    } catch (err) {
      // 忽略页面未就绪时的调用异常
    }
  }

  private pushDevicesToMap(): void {
    const payload = JSON.stringify(JSON.stringify(this.members));
    this.runMapJs(`window.updateDevices(${payload})`);
  }

  private startAutoSyncTimer(): void {
    if (this.syncTimer !== -1) {
      clearInterval(this.syncTimer);
    }
    this.syncTimer = setInterval(() => {
      if (this.hasValidApiConfig()) {
        this.syncMembers();
      }
    }, 15000);
  }

  private async syncMembers(): Promise<void> {
    if (this.isSyncing || !this.hasValidApiConfig()) {
      return;
    }
    this.isSyncing = true;
    const res = await fetchFamilyMembers(this.webUrl, this.loginEmail, this.loginPassword);
    this.isSyncing = false;
    if (res.ok) {
      this.members = res.members;
      const now = new Date();
      const hh = now.getHours().toString().padStart(2, '0');
      const mm = now.getMinutes().toString().padStart(2, '0');
      this.syncStatus = `${res.members.length} 台设备 · ${hh}:${mm}`;
      this.pushDevicesToMap();
    } else {
      this.syncStatus = res.message;
    }
  }

  // ==================== 主动实时定位（点名家人） ====================
  private showLocateProgress(text: string, autoHideMs: number = 0): void {
    if (this.hideProgressTimer !== -1) {
      clearTimeout(this.hideProgressTimer);
      this.hideProgressTimer = -1;
    }
    this.locateProgressText = text;
    if (autoHideMs > 0) {
      this.hideProgressTimer = setTimeout(() => {
        this.locateProgressText = '';
        this.hideProgressTimer = -1;
      }, autoHideMs);
    }
  }

  private async triggerLocateRequest(target?: FamilyMember): Promise<void> {
    if (!this.hasValidApiConfig()) {
      this.showLocateProgress('请先在「设置」填写服务器与账号', 3500);
      this.currentTab = 2;
      this.tabsController.changeIndex(2);
      return;
    }
    if (this.locateStatusTimer !== -1) {
      clearTimeout(this.locateStatusTimer);
      this.locateStatusTimer = -1;
    }

    if (target) {
      if (this.locatingDeviceIds.indexOf(target.id) < 0) {
        this.locatingDeviceIds = this.locatingDeviceIds.concat([target.id]);
      }
      this.showLocateProgress(`正在呼叫 ${target.name} 实时定位...`);
    } else {
      this.isLocatingAll = true;
      const ids: Array<number> = [];
      for (let i = 0; i < this.members.length; i++) {
        if (this.members[i].uniqueId !== this.deviceId) {
          ids.push(this.members[i].id);
        }
      }
      this.locatingDeviceIds = ids;
      this.showLocateProgress('正在向家人发送实时定位指令...');
    }

    const res = await requestFamilyLocate(
      this.webUrl,
      this.loginEmail,
      this.loginPassword,
      target ? target.id : undefined,
      target ? undefined : this.deviceId
    );

    if (!res.ok) {
      this.isLocatingAll = false;
      this.locatingDeviceIds = [];
      this.showLocateProgress(res.message || '发起定位失败', 4500);
      return;
    }

    const pendingIds: Array<number> = [];
    let anyOffline: boolean = false;
    for (let i = 0; i < res.targets.length; i++) {
      if (res.targets[i].status !== 'completed') {
        pendingIds.push(res.targets[i].deviceId);
      }
      if (!res.targets[i].listenerOnline) {
        anyOffline = true;
      }
    }
    this.locatingDeviceIds = pendingIds;

    if (res.done && res.completedCount > 0) {
      this.isLocatingAll = false;
      this.locatingDeviceIds = [];
      await this.syncMembers();
      const okMsg = target ? `${target.name} 位置已是最新！` : `已更新 ${res.completedCount} 台最新位置！`;
      this.showLocateProgress(okMsg, 4000);
      return;
    }

    const waitTip = target
      ? (anyOffline ? `已发送，${target.name} 后台可能未开，等待中...` : `已呼叫 ${target.name}，等待实时回报...`)
      : `已呼叫 ${res.totalCount} 台设备，等待实时回报...`;
    this.showLocateProgress(waitTip);

    this.scheduleLocateStatusPoll(
      res.batchId,
      target ? target.name : '',
      target ? target.id : -1,
      res.completedCount,
      0
    );
  }

  private scheduleLocateStatusPoll(
    batchId: string,
    targetName: string,
    focusDeviceId: number,
    lastCompleted: number,
    attempt: number
  ): void {
    this.locateStatusTimer = setTimeout(async () => {
      this.locateStatusTimer = -1;
      const st = await fetchLocateStatus(this.webUrl, this.loginEmail, this.loginPassword, batchId);
      if (!st.ok) {
        this.isLocatingAll = false;
        this.locatingDeviceIds = [];
        this.showLocateProgress('查询定位进度失败', 3500);
        return;
      }

      let newCompleted = lastCompleted;
      if (st.completedCount > lastCompleted) {
        newCompleted = st.completedCount;
        await this.syncMembers();
        if (focusDeviceId >= 0) {
          this.runMapJs(`window.focusDevice(${focusDeviceId})`);
        }
      }

      const activeIds: Array<number> = [];
      for (let i = 0; i < st.targets.length; i++) {
        if (st.targets[i].status === 'pending' || st.targets[i].status === 'delivered') {
          activeIds.push(st.targets[i].deviceId);
        }
      }
      this.locatingDeviceIds = activeIds;

      const reachedTimeout = attempt >= 11;
      if (st.done || reachedTimeout) {
        this.isLocatingAll = false;
        this.locatingDeviceIds = [];
        await this.syncMembers();
        let doneMsg = '';
        if (st.completedCount >= st.totalCount && st.totalCount > 0) {
          doneMsg = targetName.length > 0 ? `${targetName} 已更新实时位置！` : `全部 ${st.totalCount} 台已更新最新位置！`;
        } else if (st.completedCount > 0) {
          doneMsg = `已更新 ${st.completedCount}/${st.totalCount} 台（其余可能离线）`;
        } else {
          doneMsg = targetName.length > 0
            ? `${targetName} 暂未响应（可能离线或未开守护）`
            : '暂未收到设备响应（可能离线或未开守护）';
        }
        this.showLocateProgress(doneMsg, 5000);
      } else {
        const secStr = Math.floor(((attempt + 1) * 15) / 10);
        const progressTip = targetName.length > 0
          ? `等待 ${targetName} 回报坐标 (${secStr}s)...`
          : `已收到 ${st.completedCount}/${st.totalCount} 台，继续等待...`;
        this.showLocateProgress(progressTip);
        this.scheduleLocateStatusPoll(batchId, targetName, focusDeviceId, newCompleted, attempt + 1);
      }
    }, 1500);
  }

  private delayMs(ms: number): Promise<void> {
    return new Promise<void>((resolve) => {
      setTimeout(() => {
        resolve();
      }, ms);
    });
  }

  private async startCommandPollingLoop(sessionId: number): Promise<void> {
    while (this.isRunning && this.pollSessionSeq === sessionId) {
      if (!isValidHttpUrl(normalizeServerUrl(this.webUrl))) {
        await this.delayMs(5000);
        continue;
      }
      const cmd = await pollDeviceCommand(
        this.webUrl,
        this.loginEmail,
        this.loginPassword,
        this.gpsUrl,
        this.deviceId,
        25
      );
      if (!this.isRunning || this.pollSessionSeq !== sessionId) {
        break;
      }
      if (cmd.hasCommand && cmd.action === 'locate') {
        const who = cmd.requestedBy.length > 0 ? cmd.requestedBy : '家人';
        this.handleOnDemandLocate(who);
      } else if (cmd.error.length > 0) {
        await this.delayMs(5000);
      }
    }
  }

  private async handleOnDemandLocate(requestedBy: string): Promise<void> {
    if (this.onDemandLocating) {
      return;
    }
    this.onDemandLocating = true;
    this.reportStatus = `收到 ${requestedBy} 的实时定位请求，正在定位...`;
    try {
      let loc: geoLocationManager.Location | null = null;
      try {
        const req: geoLocationManager.SingleLocationRequest = {
          locatingPriority: geoLocationManager.LocatingPriority.PRIORITY_LOCATING_SPEED,
          locatingTimeoutMs: 10000
        };
        loc = await geoLocationManager.getCurrentLocation(req);
      } catch (_singleErr) {
        try {
          loc = geoLocationManager.getLastLocation();
        } catch (_lastErr) {
          loc = null;
        }
      }
      if (loc) {
        this.lastLat = loc.latitude.toFixed(6);
        this.lastLon = loc.longitude.toFixed(6);
        this.lastBatt = batteryInfo.batterySOC;
        const speedKnots = loc.speed > 0 ? loc.speed * 1.943844 : 0;
        await this.performReport(loc.latitude, loc.longitude, this.lastBatt, speedKnots, `已响应 ${requestedBy} 实时定位`);
      } else {
        this.reportStatus = `收到 ${requestedBy} 请求，但暂未获取到定位`;
      }
    } finally {
      this.onDemandLocating = false;
    }
  }

  // ==================== 定位上报与后台保活 ====================
  private locationCallback = (location: geoLocationManager.Location): void => {
    this.lastLat = location.latitude.toFixed(6);
    this.lastLon = location.longitude.toFixed(6);
    this.lastBatt = batteryInfo.batterySOC;
    const speedKnots = location.speed > 0 ? location.speed * 1.943844 : 0;
    this.performReport(location.latitude, location.longitude, this.lastBatt, speedKnots);
  };

  private async performReport(
    lat: number,
    lon: number,
    batt: number,
    speedKnots: number = 0,
    customPrefix: string = ''
  ): Promise<void> {
    try {
      await reportLocationToTraccar(this.gpsUrl, this.deviceId, lat, lon, batt, speedKnots);
      const now = new Date();
      const hh = now.getHours().toString().padStart(2, '0');
      const mm = now.getMinutes().toString().padStart(2, '0');
      const ss = now.getSeconds().toString().padStart(2, '0');
      this.lastTime = `${hh}:${mm}:${ss}`;
      this.sendCount += 1;
      this.reportStatus = customPrefix.length > 0
        ? `${customPrefix} · ${this.lastTime}（共 ${this.sendCount} 次）`
        : `后台守护中 · 已上报 ${this.sendCount} 次`;
      if (this.hasValidApiConfig()) {
        this.syncMembers();
      }
    } catch (err) {
      const e = err as BusinessError;
      this.reportStatus = `上报失败: ${e.message}`;
    }
  }

  private async requestLocationPermissions(): Promise<boolean> {
    const context = this.getUIAbilityContext();
    const atManager = abilityAccessCtrl.createAtManager();
    const permissions: Array<Permissions> = [
      'ohos.permission.APPROXIMATELY_LOCATION',
      'ohos.permission.LOCATION'
    ];
    try {
      const result = await atManager.requestPermissionsFromUser(context, permissions);
      return result.authResults.every((code: number) => code === 0);
    } catch (err) {
      const e = err as BusinessError;
      this.reportStatus = `权限申请失败: ${e.message}`;
      return false;
    }
  }

  private async openBackgroundLocationSetting(): Promise<void> {
    const context = this.getUIAbilityContext();
    const atManager = abilityAccessCtrl.createAtManager();
    try {
      await atManager.requestPermissionOnSetting(context, ['ohos.permission.LOCATION_IN_BACKGROUND']);
      this.reportStatus = '已返回，若已设“始终允许”即可锁屏持续上报';
    } catch (err) {
      this.reportStatus = '请前往手机「设置 → 隐私和安全 → 位置服务」改为始终允许';
    }
  }

  private async startContinuousTask(): Promise<void> {
    const context = this.getUIAbilityContext();
    const wantAgentInfo: wantAgent.WantAgentInfo = {
      wants: [
        {
          bundleName: context.abilityInfo.bundleName,
          abilityName: context.abilityInfo.name
        }
      ],
      actionType: wantAgent.OperationType.START_ABILITY,
      requestCode: 0,
      actionFlags: [wantAgent.WantAgentFlags.UPDATE_PRESENT_FLAG]
    };
    try {
      const agent = await wantAgent.getWantAgent(wantAgentInfo);
      await backgroundTaskManager.startBackgroundRunning(
        context,
        backgroundTaskManager.BackgroundMode.LOCATION,
        agent
      );
    } catch (err) {
      const e = err as BusinessError;
      this.reportStatus = `后台保活提示(${e.code})：请确认授予“始终允许”`;
    }
  }

  private async stopContinuousTask(): Promise<void> {
    try {
      await backgroundTaskManager.stopBackgroundRunning(this.getUIAbilityContext());
    } catch (err) {
      // 忽略停止异常
    }
  }

  private async startTracking(): Promise<void> {
    if (this.isRunning || this.isStartingTracking) {
      return;
    }
    this.isStartingTracking = true;
    try {
      this.saveSettingsOnly();
      if (!isValidHttpUrl(this.gpsUrl)) {
        this.reportStatus = '请先到「设置」填写 5055 上报地址';
        return;
      }
      const granted = await this.requestLocationPermissions();
      if (!granted) {
        this.reportStatus = '未授予位置权限，请先允许定位';
        return;
      }
      await this.startContinuousTask();
      const sec = parseInt(this.intervalInput, 10);
      const safeSec = isNaN(sec) || sec < 10 ? 30 : sec;
      const request: geoLocationManager.LocationRequest = {
        priority: geoLocationManager.LocationRequestPriority.FIRST_FIX,
        scenario: geoLocationManager.LocationRequestScenario.UNSET,
        timeInterval: safeSec,
        distanceInterval: 0,
        maxAccuracy: 0
      };
      geoLocationManager.on('locationChange', request, this.locationCallback);
      this.isRunning = true;
      this.reportStatus = '守护已启动，等待首个定位...';
      this.pollSessionSeq += 1;
      this.startCommandPollingLoop(this.pollSessionSeq);
    } catch (err) {
      const e = err as BusinessError;
      this.reportStatus = `启动定位失败: ${e.message}`;
    } finally {
      this.isStartingTracking = false;
    }
  }

  private async stopTracking(): Promise<void> {
    this.pollSessionSeq += 1;
    try {
      geoLocationManager.off('locationChange', this.locationCallback);
    } catch (err) {
      // 忽略
    }
    await this.stopContinuousTask();
    this.isRunning = false;
    this.reportStatus = '已停止定位守护';
  }

  private async reportOnceNow(): Promise<void> {
    this.saveSettingsOnly();
    if (!isValidHttpUrl(this.gpsUrl)) {
      this.reportStatus = '请先到「设置」填写 5055 上报地址';
      return;
    }
    const granted = await this.requestLocationPermissions();
    if (!granted) {
      this.reportStatus = '未授予位置权限';
      return;
    }
    this.reportStatus = '正在获取当前位置...';
    try {
      const req: geoLocationManager.SingleLocationRequest = {
        locatingPriority: geoLocationManager.LocatingPriority.PRIORITY_LOCATING_SPEED,
        locatingTimeoutMs: 15000
      };
      const loc = await geoLocationManager.getCurrentLocation(req);
      this.lastLat = loc.latitude.toFixed(6);
      this.lastLon = loc.longitude.toFixed(6);
      this.lastBatt = batteryInfo.batterySOC;
      const speedKnots = loc.speed > 0 ? loc.speed * 1.943844 : 0;
      await this.performReport(loc.latitude, loc.longitude, this.lastBatt, speedKnots);
    } catch (err) {
      const e = err as BusinessError;
      this.reportStatus = `单次定位失败(${e.code}): ${e.message}`;
    }
  }

  // ==================== UI 组件构建器 ====================
  @Builder
  TabItemBuilder(index: number, iconText: string, label: string) {
    Column({ space: 3 }) {
      Text(iconText)
        .fontSize(20)
        .fontColor(this.currentTab === index ? '#0A59F7' : '#8A94A6')
      Text(label)
        .fontSize(11)
        .fontWeight(this.currentTab === index ? FontWeight.Bold : FontWeight.Normal)
        .fontColor(this.currentTab === index ? '#0A59F7' : '#8A94A6')
    }
    .width('100%')
    .height('100%')
    .justifyContent(FlexAlign.Center)
  }

  @Builder
  MapFloatingButton(label: string, onTap: () => void) {
    Button(label)
      .width(44)
      .height(44)
      .fontSize(18)
      .fontWeight(FontWeight.Medium)
      .fontColor('#1F2937')
      .backgroundColor('#F2FFFFFF')
      .borderRadius(22)
      .shadow({ radius: 14, color: '#24000000', offsetX: 0, offsetY: 4 })
      .onClick(onTap)
  }

  @Builder
  FamilyMemberCard(member: FamilyMember) {
    Column({ space: 8 }) {
      Row({ space: 10 }) {
        Stack({ alignContent: Alignment.BottomEnd }) {
          Row() {
            Text(member.name.length > 0 ? member.name.slice(0, 1) : '?')
              .fontSize(16)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
          }
          .width(38)
          .height(38)
          .borderRadius(19)
          .backgroundColor(member.color)
          .justifyContent(FlexAlign.Center)

          Row()
            .width(11)
            .height(11)
            .borderRadius(6)
            .backgroundColor(member.online ? '#10B981' : '#9CA3AF')
            .border({ width: 2, color: '#FFFFFF' })
        }

        Column({ space: 2 }) {
          Text(member.name)
            .fontSize(14)
            .fontWeight(FontWeight.Bold)
            .fontColor('#111827')
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
          Text(member.timeText)
            .fontSize(11)
            .fontColor(member.online ? '#059669' : '#6B7280')
        }
        .alignItems(HorizontalAlign.Start)
        .layoutWeight(1)
      }
      .width('100%')

      Row() {
        Text(member.battery >= 0 ? `电量 ${Math.round(member.battery)}%` : '电量 --')
          .fontSize(11)
          .fontWeight(FontWeight.Medium)
          .fontColor(member.battery >= 0 && member.battery <= 20 ? '#DC2626' : '#059669')
          .padding({ left: 8, right: 8, top: 3, bottom: 3 })
          .backgroundColor(member.battery >= 0 && member.battery <= 20 ? '#FEF2F2' : '#ECFDF5')
          .borderRadius(10)

        Blank()

        Text(member.speedKmh > 2 ? `${member.speedKmh.toFixed(0)} km/h` : '静止')
          .fontSize(11)
          .fontColor('#6B7280')
      }
      .width('100%')

      Button(this.locatingDeviceIds.indexOf(member.id) >= 0 ? '正在定位...' : '📍 立即定位')
        .width('100%')
        .height(30)
        .fontSize(11)
        .fontWeight(FontWeight.Bold)
        .fontColor(this.locatingDeviceIds.indexOf(member.id) >= 0 ? '#FFFFFF' : '#0A59F7')
        .backgroundColor(this.locatingDeviceIds.indexOf(member.id) >= 0 ? '#0A59F7' : '#EFF6FF')
        .borderRadius(10)
        .onClick(() => {
          this.selectedMemberId = member.id;
          this.runMapJs(`window.focusDevice(${member.id})`);
          this.triggerLocateRequest(member);
        })
    }
    .width(172)
    .padding(12)
    .backgroundColor('#FAFFFFFF')
    .borderRadius(18)
    .border({
      width: this.selectedMemberId === member.id ? 2 : 1,
      color: this.selectedMemberId === member.id ? '#0A59F7' : '#EAECEF'
    })
    .shadow({ radius: 16, color: '#20000000', offsetX: 0, offsetY: 6 })
    .onClick(() => {
      this.selectedMemberId = member.id;
      this.runMapJs(`window.focusDevice(${member.id})`);
    })
  }

  @Builder
  MapTabContent() {
    Stack() {
      // 底层全屏地图（支持高德/百度切换）
      Web({ src: $rawfile('map.html'), controller: this.mapWebController })
        .javaScriptAccess(true)
        .domStorageAccess(true)
        .mixedMode(MixedMode.All)
        .onPageEnd(() => {
          this.mapPageReady = true;
          this.runMapJs(`window.setMapProvider('${this.mapProvider}')`);
          this.pushDevicesToMap();
        })
        .width('100%')
        .height('100%')

      // 顶部悬浮毛玻璃状态栏 + 地图切换按钮
      Column() {
        Row({ space: 10 }) {
          Row({ space: 8 }) {
            Row()
              .width(9)
              .height(9)
              .borderRadius(5)
              .backgroundColor(this.isRunning ? '#10B981' : '#9CA3AF')
            Column({ space: 1 }) {
              Text('家庭守护')
                .fontSize(14)
                .fontWeight(FontWeight.Bold)
                .fontColor('#111827')
              Text(this.syncStatus)
                .fontSize(11)
                .fontColor('#6B7280')
                .maxLines(1)
            }
            .alignItems(HorizontalAlign.Start)
          }
          .padding({ left: 14, right: 14, top: 8, bottom: 8 })
          .backgroundColor('#F0FFFFFF')
          .borderRadius(24)
          .shadow({ radius: 14, color: '#22000000', offsetX: 0, offsetY: 4 })
          .layoutWeight(1)

          Button(`${getProviderTitle(this.mapProvider).replace('地图', '')} ▾`)
            .height(42)
            .fontSize(13)
            .fontWeight(FontWeight.Medium)
            .fontColor('#0A59F7')
            .backgroundColor('#F5FFFFFF')
            .borderRadius(21)
            .padding({ left: 14, right: 14 })
            .shadow({ radius: 14, color: '#22000000', offsetX: 0, offsetY: 4 })
            .onClick(() => {
              this.showProviderPicker = !this.showProviderPicker;
            })
        }
        .width('100%')
        .padding({ left: 14, right: 14, top: 12 })

        // 地图源快速切换弹层
        if (this.showProviderPicker) {
          Column({ space: 10 }) {
            Row() {
              Text('选择地图底图（已自动纠偏无偏移）')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor('#1F2937')
              Blank()
              Text('收起')
                .fontSize(12)
                .fontColor('#6B7280')
                .onClick(() => {
                  this.showProviderPicker = false;
                })
            }
            .width('100%')

            Grid() {
              ForEach(MAP_PROVIDERS, (item: MapProviderOption) => {
                GridItem() {
                  Column({ space: 4 }) {
                    Row() {
                      Text(item.title)
                        .fontSize(13)
                        .fontWeight(FontWeight.Bold)
                        .fontColor(this.mapProvider === item.id ? '#0A59F7' : '#1F2937')
                      Blank()
                      Text(item.tag)
                        .fontSize(10)
                        .fontColor(item.tag === '高德' ? '#0A59F7' : '#E11D48')
                        .padding({ left: 6, right: 6, top: 2, bottom: 2 })
                        .backgroundColor(item.tag === '高德' ? '#EFF6FF' : '#FFF1F2')
                        .borderRadius(6)
                    }
                    .width('100%')
                    Text(item.subtitle)
                      .fontSize(11)
                      .fontColor('#6B7280')
                      .width('100%')
                  }
                  .width('100%')
                  .padding(10)
                  .backgroundColor(this.mapProvider === item.id ? '#EFF6FF' : '#F8FAFC')
                  .border({
                    width: this.mapProvider === item.id ? 1.5 : 1,
                    color: this.mapProvider === item.id ? '#0A59F7' : '#E5E7EB',
                    radius: 12
                  })
                  .onClick(() => {
                    this.selectMapProvider(item.id);
                  })
                }
              }, (item: MapProviderOption) => item.id)
            }
            .columnsTemplate('1fr 1fr')
            .columnsGap(8)
            .rowsGap(8)
            .width('100%')
            .height(132)
          }
          .width('92%')
          .padding(14)
          .margin({ top: 10 })
          .backgroundColor('#FAFFFFFF')
          .borderRadius(18)
          .shadow({ radius: 22, color: '#2E000000', offsetX: 0, offsetY: 8 })
        }
      }
      .width('100%')
      .position({ x: 0, y: 0 })

      // 右侧悬浮操作按钮群
      Column({ space: 10 }) {
        this.MapFloatingButton('+', () => {
          this.runMapJs('window.zoomIn()');
        })
        this.MapFloatingButton('−', () => {
          this.runMapJs('window.zoomOut()');
        })
        this.MapFloatingButton('◎', () => {
          this.selectedMemberId = -1;
          this.runMapJs('window.fitAllDevices()');
        })
        this.MapFloatingButton('↻', () => {
          this.syncMembers();
        })
      }
      .position({ right: 14, bottom: 208 })

      // 底部实时点名条 + 家人卡片轮播 / 未配置引导条
      Column() {
        if (this.members.length > 0) {
          Row({ space: 8 }) {
            Button(this.isLocatingAll ? '📡 正在呼叫家人...' : '📡 实时获取家人位置')
              .height(36)
              .fontSize(12)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
              .backgroundColor('#0A59F7')
              .borderRadius(18)
              .padding({ left: 14, right: 14 })
              .shadow({ radius: 12, color: '#330A59F7', offsetX: 0, offsetY: 4 })
              .onClick(() => {
                this.triggerLocateRequest();
              })

            if (this.locateProgressText.length > 0) {
              Text(this.locateProgressText)
                .fontSize(11)
                .fontColor('#1F2937')
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
                .padding({ left: 10, right: 10, top: 6, bottom: 6 })
                .backgroundColor('#F0FFFFFF')
                .borderRadius(14)
                .shadow({ radius: 10, color: '#1F000000', offsetX: 0, offsetY: 3 })
                .layoutWeight(1)
            }
          }
          .width('100%')
          .padding({ left: 14, right: 14, bottom: 6 })

          Scroll() {
            Row({ space: 10 }) {
              ForEach(this.members, (member: FamilyMember) => {
                this.FamilyMemberCard(member)
              }, (member: FamilyMember) => `${member.id}_${member.lat}_${member.lon}_${member.battery}_${this.locatingDeviceIds.indexOf(member.id) >= 0}`)
            }
            .padding({ left: 14, right: 14, top: 4, bottom: 10 })
          }
          .scrollable(ScrollDirection.Horizontal)
          .scrollBar(BarState.Off)
          .width('100%')
        } else {
          Row({ space: 12 }) {
            Column({ space: 3 }) {
              Text(this.hasValidApiConfig() ? '暂未拉取到设备位置' : '只需一步，连接你的家庭服务器')
                .fontSize(14)
                .fontWeight(FontWeight.Bold)
                .fontColor('#111827')
              Text(this.hasValidApiConfig() ? '请点右侧刷新按钮，或确认笔记本服务在线' : '在「设置」填入 8082 地址和 Traccar 登录账号')
                .fontSize(12)
                .fontColor('#6B7280')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)

            Button(this.hasValidApiConfig() ? '重试' : '去设置')
              .height(36)
              .fontSize(13)
              .backgroundColor('#0A59F7')
              .borderRadius(18)
              .onClick(() => {
                if (this.hasValidApiConfig()) {
                  this.syncMembers();
                } else {
                  this.currentTab = 2;
                  this.tabsController.changeIndex(2);
                }
              })
          }
          .width('92%')
          .padding(14)
          .margin({ bottom: 14 })
          .backgroundColor('#FAFFFFFF')
          .borderRadius(18)
          .shadow({ radius: 18, color: '#24000000', offsetX: 0, offsetY: 6 })
        }
      }
      .width('100%')
      .position({ left: 0, bottom: 18 })
    }
    .width('100%')
    .height('100%')
  }

  @Builder
  ReportTabContent() {
    Scroll() {
      Column({ space: 16 }) {
        // 渐变主视觉状态卡片
        Column({ space: 14 }) {
          Row() {
            Column({ space: 4 }) {
              Text('本机位置守护')
                .fontSize(22)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
              Text(this.reportStatus)
                .fontSize(13)
                .fontColor('#E0EAFF')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)

            Text(this.isRunning ? '守护中' : '已暂停')
              .fontSize(12)
              .fontWeight(FontWeight.Bold)
              .fontColor(this.isRunning ? '#065F46' : '#334155')
              .padding({ left: 12, right: 12, top: 6, bottom: 6 })
              .backgroundColor(this.isRunning ? '#D1FAE5' : '#E2E8F0')
              .borderRadius(16)
          }
          .width('100%')

          Row({ space: 10 }) {
            Column({ space: 4 }) {
              Text('当前电量')
                .fontSize(11)
                .fontColor('#CBD5E1')
              Text(`${this.lastBatt}%`)
                .fontSize(20)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
            }
            .layoutWeight(1)
            .padding(12)
            .backgroundColor('#24FFFFFF')
            .borderRadius(14)
            .alignItems(HorizontalAlign.Start)

            Column({ space: 4 }) {
              Text('上次上报')
                .fontSize(11)
                .fontColor('#CBD5E1')
              Text(this.lastTime)
                .fontSize(20)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
            }
            .layoutWeight(1)
            .padding(12)
            .backgroundColor('#24FFFFFF')
            .borderRadius(14)
            .alignItems(HorizontalAlign.Start)

            Column({ space: 4 }) {
              Text('累计上报')
                .fontSize(11)
                .fontColor('#CBD5E1')
              Text(`${this.sendCount} 次`)
                .fontSize(20)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
            }
            .layoutWeight(1)
            .padding(12)
            .backgroundColor('#24FFFFFF')
            .borderRadius(14)
            .alignItems(HorizontalAlign.Start)
          }
          .width('100%')

          Row() {
            Text(`设备 ID：${this.deviceId}`)
              .fontSize(12)
              .fontColor('#E2E8F0')
            Blank()
            Text(`坐标：${this.lastLat}, ${this.lastLon}`)
              .fontSize(12)
              .fontColor('#E2E8F0')
          }
          .width('100%')
        }
        .width('100%')
        .padding(20)
        .borderRadius(22)
        .linearGradient({
          direction: GradientDirection.RightBottom,
          colors: this.isRunning
            ? [['#0A59F7', 0.0], ['#2563EB', 0.55], ['#0EA5E9', 1.0]]
            : [['#334155', 0.0], ['#475569', 1.0]]
        })
        .shadow({ radius: 20, color: '#260A59F7', offsetX: 0, offsetY: 8 })

        // 主开关按钮
        Button(this.isRunning ? '停止后台定位守护' : '开启后台定位守护')
          .width('100%')
          .height(52)
          .fontSize(16)
          .fontWeight(FontWeight.Bold)
          .borderRadius(26)
          .backgroundColor(this.isRunning ? '#EF4444' : '#0A59F7')
          .shadow({ radius: 14, color: this.isRunning ? '#33EF4444' : '#330A59F7', offsetX: 0, offsetY: 6 })
          .onClick(() => {
            if (this.isRunning) {
              this.stopTracking();
            } else {
              this.startTracking();
            }
          })

        // 打开 App 自动开启守护开关
        Row({ space: 12 }) {
          Column({ space: 4 }) {
            Text('打开 App 时自动开启守护')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor('#111827')
            Text('启动后即刻上报并监听“立即定位”指令')
              .fontSize(12)
              .fontColor('#6B7280')
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)

          Toggle({ type: ToggleType.Switch, isOn: this.autoStartTracking })
            .selectedColor('#0A59F7')
            .onChange((isOn: boolean) => {
              this.autoStartTracking = isOn;
              this.saveSettingsOnly();
              if (isOn && !this.isRunning && isValidHttpUrl(normalizeServerUrl(this.gpsUrl))) {
                this.startTracking();
              }
            })
        }
        .width('100%')
        .padding({ left: 16, right: 16, top: 14, bottom: 14 })
        .backgroundColor('#FFFFFF')
        .borderRadius(16)
        .shadow({ radius: 12, color: '#10000000', offsetX: 0, offsetY: 3 })

        // 快捷操作双卡片
        Row({ space: 12 }) {
          Column({ space: 6 }) {
            Text('立即上报一次')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor('#111827')
            Text('马上获取位置并测试发送')
              .fontSize(12)
              .fontColor('#6B7280')
          }
          .layoutWeight(1)
          .padding(16)
          .backgroundColor('#FFFFFF')
          .borderRadius(16)
          .alignItems(HorizontalAlign.Start)
          .shadow({ radius: 12, color: '#10000000', offsetX: 0, offsetY: 3 })
          .onClick(() => {
            this.reportOnceNow();
          })

          Column({ space: 6 }) {
            Text('后台始终允许')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor('#111827')
            Text('锁屏不断联的关键权限')
              .fontSize(12)
              .fontColor('#6B7280')
          }
          .layoutWeight(1)
          .padding(16)
          .backgroundColor('#FFFFFF')
          .borderRadius(16)
          .alignItems(HorizontalAlign.Start)
          .shadow({ radius: 12, color: '#10000000', offsetX: 0, offsetY: 3 })
          .onClick(() => {
            this.openBackgroundLocationSetting();
          })
        }
        .width('100%')

        // 保活小贴士
        Column({ space: 8 }) {
          Text('鸿蒙省电与保活建议')
            .fontSize(14)
            .fontWeight(FontWeight.Bold)
            .fontColor('#1F2937')
          Text('1. 开启后通知栏会保持定位运行提示，这是鸿蒙合法后台长时任务机制。\n2. 首次测通后建议去「设置」把上报间隔调成 120~300 秒，更省电。\n3. 记得点上方「后台始终允许」，确保熄屏后也能持续定位。')
            .fontSize(13)
            .fontColor('#6B7280')
            .lineHeight(22)
        }
        .width('100%')
        .padding(16)
        .backgroundColor('#FFFFFF')
        .borderRadius(16)
        .alignItems(HorizontalAlign.Start)
      }
      .width('100%')
      .padding(16)
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#F3F5F9')
  }

  @Builder
  SettingsTabContent() {
    Scroll() {
      Column({ space: 16 }) {
        Text('设置与地图偏好')
          .fontSize(22)
          .fontWeight(FontWeight.Bold)
          .fontColor('#111827')
          .width('100%')

        // 地图源选择卡片
        Column({ space: 12 }) {
          Row() {
            Text('地图引擎选择')
              .fontSize(16)
              .fontWeight(FontWeight.Bold)
              .fontColor('#111827')
            Blank()
            Text('自动坐标纠偏')
              .fontSize(11)
              .fontColor('#059669')
              .padding({ left: 8, right: 8, top: 3, bottom: 3 })
              .backgroundColor('#ECFDF5')
              .borderRadius(10)
          }
          .width('100%')

          Grid() {
            ForEach(MAP_PROVIDERS, (item: MapProviderOption) => {
              GridItem() {
                Column({ space: 5 }) {
                  Row() {
                    Text(item.title)
                      .fontSize(14)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(this.mapProvider === item.id ? '#0A59F7' : '#1F2937')
                    Blank()
                    Text(item.tag)
                      .fontSize(10)
                      .fontColor(item.tag === '高德' ? '#0A59F7' : '#E11D48')
                      .padding({ left: 6, right: 6, top: 2, bottom: 2 })
                      .backgroundColor(item.tag === '高德' ? '#DBEAFE' : '#FFE4E6')
                      .borderRadius(6)
                  }
                  .width('100%')

                  Text(item.subtitle)
                    .fontSize(11)
                    .fontColor('#6B7280')
                    .width('100%')
                }
                .width('100%')
                .padding(12)
                .backgroundColor(this.mapProvider === item.id ? '#EFF6FF' : '#F8FAFC')
                .border({
                  width: this.mapProvider === item.id ? 2 : 1,
                  color: this.mapProvider === item.id ? '#0A59F7' : '#E5E7EB',
                  radius: 14
                })
                .onClick(() => {
                  this.selectMapProvider(item.id);
                  this.settingTip = `已切换为「${item.title}」`;
                })
              }
            }, (item: MapProviderOption) => item.id)
          }
          .columnsTemplate('1fr 1fr')
          .columnsGap(10)
          .rowsGap(10)
          .width('100%')
          .height(148)
        }
        .width('100%')
        .padding(16)
        .backgroundColor('#FFFFFF')
        .borderRadius(18)
        .shadow({ radius: 12, color: '#0D000000', offsetX: 0, offsetY: 3 })

        // 服务器与 Traccar 账号配置
        Column({ space: 10 }) {
          Text('家庭服务器与账号')
            .fontSize(16)
            .fontWeight(FontWeight.Bold)
            .fontColor('#111827')
            .width('100%')

          Text('8082 服务器地址（用于同步全家位置）')
            .fontSize(12)
            .fontColor('#6B7280')
          TextInput({ text: this.webUrl, placeholder: 'http://你的8082穿透地址:端口' })
            .backgroundColor('#F8FAFC')
            .borderRadius(10)
            .onChange((v: string) => { this.webUrl = v; })

          Text('Traccar 登录邮箱')
            .fontSize(12)
            .fontColor('#6B7280')
            .margin({ top: 4 })
          TextInput({ text: this.loginEmail, placeholder: '阶段一注册的管理员邮箱' })
            .backgroundColor('#F8FAFC')
            .borderRadius(10)
            .onChange((v: string) => { this.loginEmail = v; })

          Text('Traccar 登录密码')
            .fontSize(12)
            .fontColor('#6B7280')
            .margin({ top: 4 })
          TextInput({ text: this.loginPassword, placeholder: '阶段一设置的管理员密码' })
            .type(InputType.Password)
            .showPasswordIcon(true)
            .backgroundColor('#F8FAFC')
            .borderRadius(10)
            .onChange((v: string) => { this.loginPassword = v; })

          Divider().color('#F1F5F9').margin({ top: 6, bottom: 2 })

          Text('5055 定位上报地址（用于上传本机位置）')
            .fontSize(12)
            .fontColor('#6B7280')
          TextInput({ text: this.gpsUrl, placeholder: 'http://你的5055穿透地址:端口' })
            .enabled(!this.isRunning)
            .backgroundColor('#F8FAFC')
            .borderRadius(10)
            .onChange((v: string) => { this.gpsUrl = v; })

          Row({ space: 10 }) {
            Column({ space: 6 }) {
              Text('本机设备 ID')
                .fontSize(12)
                .fontColor('#6B7280')
              TextInput({ text: this.deviceId, placeholder: 'huawei01' })
                .enabled(!this.isRunning)
                .backgroundColor('#F8FAFC')
                .borderRadius(10)
                .onChange((v: string) => { this.deviceId = v; })
            }
            .layoutWeight(1)
            .alignItems(HorizontalAlign.Start)

            Column({ space: 6 }) {
              Text('上报间隔(秒)')
                .fontSize(12)
                .fontColor('#6B7280')
              TextInput({ text: this.intervalInput, placeholder: '30' })
                .type(InputType.Number)
                .enabled(!this.isRunning)
                .backgroundColor('#F8FAFC')
                .borderRadius(10)
                .onChange((v: string) => { this.intervalInput = v; })
            }
            .width(120)
            .alignItems(HorizontalAlign.Start)
          }
          .width('100%')
          .margin({ top: 4 })

          if (this.settingTip.length > 0) {
            Text(this.settingTip)
              .fontSize(13)
              .fontColor('#0A59F7')
              .margin({ top: 4 })
          }

          Button('保存并测试连接')
            .width('100%')
            .height(46)
            .margin({ top: 8 })
            .fontSize(15)
            .fontWeight(FontWeight.Bold)
            .borderRadius(23)
            .backgroundColor('#0A59F7')
            .onClick(() => {
              this.saveAndTestConnection();
            })
        }
        .width('100%')
        .padding(16)
        .backgroundColor('#FFFFFF')
        .borderRadius(18)
        .alignItems(HorizontalAlign.Start)
        .shadow({ radius: 12, color: '#0D000000', offsetX: 0, offsetY: 3 })

        // 应用版本检查卡片（鸿蒙受系统限制，提供版本提醒与更新指引）
        Column({ space: 8 }) {
          Row() {
            Column({ space: 3 }) {
              Text('应用版本检查')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor('#111827')
              Text(`当前版本：v${CURRENT_APP_VERSION}`)
                .fontSize(12)
                .fontColor('#6B7280')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)

            Button(this.isCheckingVersion ? '检查中...' : '检查更新')
              .height(34)
              .fontSize(13)
              .fontColor('#0A59F7')
              .backgroundColor('#EFF6FF')
              .borderRadius(17)
              .onClick(() => {
                this.checkServerVersion();
              })
          }
          .width('100%')

          if (this.versionCheckTip.length > 0) {
            Text(this.versionCheckTip)
              .fontSize(12)
              .fontColor('#374151')
              .lineHeight(18)
              .width('100%')
          }
        }
        .width('100%')
        .padding(16)
        .backgroundColor('#FFFFFF')
        .borderRadius(18)
        .shadow({ radius: 12, color: '#0D000000', offsetX: 0, offsetY: 3 })

        // 原版 Traccar 管理后台快捷入口
        Row() {
          Column({ space: 3 }) {
            Text('Traccar 原版管理后台')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor('#111827')
            Text('查看历史轨迹回放、新增设备或配置电子围栏')
              .fontSize(12)
              .fontColor('#6B7280')
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)

          Button('打开')
            .height(34)
            .fontSize(13)
            .fontColor('#0A59F7')
            .backgroundColor('#EFF6FF')
            .borderRadius(17)
            .onClick(() => {
              if (isValidHttpUrl(normalizeServerUrl(this.webUrl))) {
                this.showAdminWebModal = true;
              } else {
                this.settingTip = '请先填写 8082 服务器地址';
              }
            })
        }
        .width('100%')
        .padding(16)
        .backgroundColor('#FFFFFF')
        .borderRadius(18)
        .shadow({ radius: 12, color: '#0D000000', offsetX: 0, offsetY: 3 })
      }
      .width('100%')
      .padding(16)
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#F3F5F9')
  }

  build() {
    Stack() {
      Tabs({ barPosition: BarPosition.End, index: this.currentTab, controller: this.tabsController }) {
        TabContent() {
          this.MapTabContent()
        }
        .tabBar(this.TabItemBuilder(0, '🗺', '地图'))

        TabContent() {
          this.ReportTabContent()
        }
        .tabBar(this.TabItemBuilder(1, '📡', '守护'))

        TabContent() {
          this.SettingsTabContent()
        }
        .tabBar(this.TabItemBuilder(2, '⚙', '设置'))
      }
      .barHeight(58)
      .barBackgroundColor('#FFFFFF')
      .onChange((index: number) => {
        this.currentTab = index;
        if (index === 0) {
          this.showProviderPicker = false;
          this.syncMembers();
        }
      })
      .width('100%')
      .height('100%')

      // 原版 Traccar 管理后台全屏弹层
      if (this.showAdminWebModal) {
        Column() {
          Row() {
            Text('Traccar 管理后台')
              .fontSize(17)
              .fontWeight(FontWeight.Bold)
              .fontColor('#111827')
              .layoutWeight(1)
            Button('关闭')
              .height(32)
              .fontSize(13)
              .fontColor('#374151')
              .backgroundColor('#E5E7EB')
              .borderRadius(16)
              .onClick(() => {
                this.showAdminWebModal = false;
                this.syncMembers();
              })
          }
          .width('100%')
          .padding({ left: 16, right: 16, top: 12, bottom: 12 })
          .backgroundColor('#FFFFFF')

          Web({ src: normalizeServerUrl(this.webUrl), controller: this.adminWebController })
            .javaScriptAccess(true)
            .domStorageAccess(true)
            .mixedMode(MixedMode.All)
            .width('100%')
            .layoutWeight(1)
        }
        .width('100%')
        .height('100%')
        .backgroundColor('#FFFFFF')
      }
    }
    .width('100%')
    .height('100%')
  }
}
