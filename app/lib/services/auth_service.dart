/// 跨平台 SSO 鉴权入口。
///
/// 通过条件导入隔离平台差异，避免 dart:html 在移动 / 桌面端编译报错：
/// - Web：PKCE 授权码流程（弹窗 + 监听网关 postMessage）
/// - 其它平台：设备码（device-code）流程
export 'auth_service_io.dart' if (dart.library.html) 'auth_service_web.dart';
