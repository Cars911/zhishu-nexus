// ignore_for_file: deprecated_member_use
import 'dart:async';
import 'dart:convert';
import 'dart:math';
import 'dart:html' as html;

import 'package:crypto/crypto.dart';

import '../config/app_config.dart';
import 'api_client.dart';
import 'secure_token_store.dart';

/// Web 平台 SSO：PKCE 授权码流程（弹窗 + 监听网关 postMessage）。
///
/// 1. 生成 PKCE verifier / challenge，构造网关地址并 window.open 弹窗
/// 2. 网关完成滑动验证 + 登录后，向 window.opener postMessage
///    {type:'login-gateway:authorized', code, state}
/// 3. 校验 origin / state 后，用 code + code_verifier 换取 token
///
/// 注：仍使用 dart:html（window.open / onMessage）。后续可迁移到 package:web。
class AuthService {
  final SecureTokenStore _store = SecureTokenStore();

  /// 发起 PKCE 登录，成功返回 token。
  Future<String> loginWithSSO() async {
    final String verifier = _pkceVerifier();
    final String challenge = _pkceChallenge(verifier);
    final String state = _randomString(24);
    final String clientOrigin = AppConfig.appOrigin;
    final Uri gateway = Uri.parse(AppConfig.ssoGatewayPageUrl);
    final Uri url = gateway.replace(
      queryParameters: <String, String>{
        'client_id': 'main-web',
        'client_origin': clientOrigin,
        'state': state,
        'code_challenge': challenge,
      },
    );

    final html.WindowBase? popup = html.window.open(url.toString(), 'ai-login');
    final Completer<Map<String, dynamic>> completer =
        Completer<Map<String, dynamic>>();
    late final StreamSubscription<html.MessageEvent> sub;
    Timer? timeout;

    sub = html.window.onMessage.listen((html.MessageEvent event) {
      if (event.origin != gateway.origin) return;
      final dynamic data = event.data;
      if (_field(data, 'type') != 'login-gateway:authorized') return;
      final dynamic code = _field(data, 'code');
      final dynamic returnedState = _field(data, 'state');
      if (code is! String || returnedState != state) return;
      sub.cancel();
      timeout?.cancel();
      if (popup != null && popup.closed != true) popup.close();
      completer.complete(_exchangeToken(code, verifier, clientOrigin));
    });

    timeout = Timer(const Duration(minutes: 5), () {
      if (!completer.isCompleted) {
        sub.cancel();
        if (popup != null && popup.closed != true) popup.close();
        completer.completeError(Exception('登录超时，请重试'));
      }
    });

    final Map<String, dynamic> result = await completer.future;
    return _completeLogin(result);
  }

  Future<Map<String, dynamic>> _exchangeToken(
    String code,
    String verifier,
    String clientOrigin,
  ) {
    return ApiClient().postSsoToken(<String, dynamic>{
      'code': code,
      'client_id': 'main-web',
      'client_origin': clientOrigin,
      'code_verifier': verifier,
    });
  }

  Future<String> _completeLogin(Map<String, dynamic> result) async {
    if (result['ok'] != true) {
      throw Exception(_str(result['message']) ?? '登录失败');
    }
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

  // ---------------- PKCE 助手 ----------------

  /// verifier = base64url(32 随机字节)，不含 '=' 填充。
  String _pkceVerifier() => base64UrlEncode(_randomBytes(32));

  /// challenge = base64url(sha256(verifier 的 ASCII 字节))，不含 '=' 填充。
  String _pkceChallenge(String verifier) {
    final Digest digest = sha256.convert(utf8.encode(verifier));
    return base64UrlEncode(digest.bytes);
  }

  List<int> _randomBytes(int n) {
    final Random rnd = Random.secure();
    return List<int>.generate(n, (_) => rnd.nextInt(256));
  }

  String _randomString(int n) {
    const String chars =
        'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
    final Random rnd = Random.secure();
    return List<String>.generate(n, (_) => chars[rnd.nextInt(chars.length)]).join();
  }

  /// 兼容 JsObject 与 Dart Map 的取值助手（postMessage 数据可能是两者之一）。
  static dynamic _field(dynamic data, String key) {
    if (data == null) return null;
    try {
      return data[key];
    } catch (_) {
      return null;
    }
  }

  static String? _str(Object? v) => v?.toString();
}
