import 'dart:async';

import 'package:url_launcher/url_launcher.dart';

import '../config/app_config.dart';
import 'api_client.dart';
import 'secure_token_store.dart';

/// 非 Web 平台（Android / iOS / Linux / macOS / Windows）SSO：设备码流程。
///
/// 1. POST /v1/sso/device/start 获取 device_code / user_code / verification_uri
/// 2. url_launcher 打开 verification_uri（用户在浏览器 / 另一设备登录授权）
/// 3. 轮询 POST /v1/sso/device/token，status=approved 时拿到 token
class AuthService {
  final SecureTokenStore _store = SecureTokenStore();

  /// 发起设备码登录，成功返回 token。
  Future<String> loginWithSSO() async {
    final String clientId = AppConfig.clientIdForPlatform();
    final Map<String, dynamic> start =
        await ApiClient().postDeviceStart(<String, dynamic>{'client_id': clientId});
    if (start['ok'] != true) {
      throw Exception(_str(start['message']) ?? '设备登录启动失败');
    }

    final String deviceCode = _str(start['device_code']) ?? '';
    final String userCode = _str(start['user_code']) ?? '';
    final String verificationUri = _str(start['verification_uri']) ?? '';
    final int interval = _int(start['interval'], 5);
    final int expiresIn = _int(start['expires_in'], 600);

    final Uri uri = Uri.parse(verificationUri).replace(
      queryParameters: <String, String>{
        'client_id': clientId,
        'user_code': userCode,
      },
    );
    await launchUrl(uri, mode: LaunchMode.externalApplication);

    final DateTime deadline =
        DateTime.now().add(Duration(seconds: expiresIn + interval * 3));
    int wait = interval;
    while (DateTime.now().isBefore(deadline)) {
      await Future<void>.delayed(Duration(seconds: wait));
      final Map<String, dynamic> poll = await ApiClient().postDeviceToken(
        <String, dynamic>{
          'client_id': clientId,
          'device_code': deviceCode,
        },
      );
      final String status = _str(poll['status']) ?? 'pending';
      if (status == 'approved' && poll['ok'] == true) {
        return _completeLogin(poll);
      } else if (status == 'expired_token') {
        throw Exception('设备登录已过期，请重新登录');
      } else if (status == 'slow_down') {
        wait += _int(poll['interval'], 5);
      }
      // pending: 继续轮询
    }
    throw Exception('设备登录超时，请重试');
  }

  /// 用 token 完成登录（持久化并返回）。
  Future<String> _completeLogin(Map<String, dynamic> result) async {
    final String? token = _str(result['token']);
    final String? username = _str(result['username']);
    if (token == null || token.isEmpty) {
      throw Exception('未获取到登录令牌');
    }
    await _store.setToken(token, username);
    return token;
  }

  Future<void> logout() => _store.clearToken();
  Future<String?> getToken() => _store.getToken();
  Future<String?> getUsername() => _store.getUsername();
  Future<void> setToken(String token, [String? username]) =>
      _store.setToken(token, username);
  Future<void> clearToken() => _store.clearToken();
  Future<bool> isLoggedIn() => _store.isLoggedIn();

  static String? _str(Object? v) => v?.toString();
  static int _int(Object? v, int fallback) {
    if (v is int) return v;
    if (v is num) return v.toInt();
    return fallback;
  }
}
