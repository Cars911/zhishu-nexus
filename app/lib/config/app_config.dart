import 'package:flutter/foundation.dart';

/// 全局配置。改这里即可切换后端地址 / 数据源 / SSO 参数。
class AppConfig {
  const AppConfig._();

  /// 局域网 IP：真机（Android / iOS / Linux / macOS）连接本机后端时填这里。
  /// Web 与 Windows 默认使用 localhost，无需修改。
  static const String lanIp = '192.168.1.100';

  /// 是否使用内置演示数据。已强制关闭，全部走真实后端。
  static const bool useMockData = false;

  /// 后端基址：Web / Windows → http://localhost:8000；其它平台 → http://<lanIp>:8000。
  static String get apiBaseUrl {
    if (kIsWeb) return 'http://localhost:8000';
    if (defaultTargetPlatform == TargetPlatform.windows) {
      return 'http://localhost:8000';
    }
    return 'http://$lanIp:8000';
  }

  /// 统一登录网关（SSO）页面地址（仅 Web PKCE 流程使用）。
  ///
  /// 架构约定：Web 端走外网网关 https://6i.auxx.cn/login-gateway/
  /// （经本地 nginx:443 + FRP 内网穿透转发到后端）。
  ///
  /// 若你在纯本地环境调试、希望直接命中本机后端托管的网关，
  /// 可临时改为 'http://localhost:8000/login-gateway/'。
  static const String ssoGatewayPageUrl = 'https://6i.auxx.cn/login-gateway/';

  /// 当前应用来源（origin）。Web 端取运行源；其它端用后端基址占位。
  /// 用于 PKCE 流程的 client_origin，必须加入网关白名单 SSO_ALLOWED_ORIGINS。
  static String get appOrigin {
    if (kIsWeb) return Uri.base.origin;
    return apiBaseUrl;
  }

  /// 网关默认放行的来源。若本地 Flutter Web 运行源不在其中，
  /// 请把该源加入后端环境变量 SSO_ALLOWED_ORIGINS（逗号分隔）。
  static const List<String> ssoAllowedOrigins = <String>[
    'http://localhost:8000',
    'http://127.0.0.1:8000',
    'http://localhost:5173',
    'http://127.0.0.1:5173',
    'http://localhost:5174',
    'http://127.0.0.1:5174',
  ];

  /// 根据平台返回 SSO client_id：
  /// - Web → "main-web"（PKCE 流程）
  /// - Android → "android" / iOS → "ios"（设备码流程）
  /// - 其它（Linux / macOS / Windows）→ "electron"
  static String clientIdForPlatform() {
    if (kIsWeb) return 'main-web';
    switch (defaultTargetPlatform) {
      case TargetPlatform.android:
        return 'android';
      case TargetPlatform.iOS:
        return 'ios';
      default:
        return 'electron';
    }
  }
}
