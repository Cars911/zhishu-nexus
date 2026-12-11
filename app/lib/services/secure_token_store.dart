import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// Token 持久化封装：移动 / 桌面 / Web 统一通过 flutter_secure_storage。
///
/// - 移动端：系统密钥链（Android 使用加密 SharedPreferences）。
/// - Web 端：浏览器 localStorage。
/// - 桌面端：系统密钥链 / 加密文件。
class SecureTokenStore {
  static const String _tokenKey = 'auth_token';
  static const String _usernameKey = 'auth_username';

  final FlutterSecureStorage _storage = const FlutterSecureStorage(
    aOptions: AndroidOptions(
      encryptedSharedPreferences: true,
    ),
  );

  /// 读取登录令牌，未登录返回 null。
  Future<String?> getToken() => _storage.read(key: _tokenKey);

  /// 读取登录用户名（预留，目前 token 解析未实现）。
  Future<String?> getUsername() => _storage.read(key: _usernameKey);

  /// 持久化令牌（与可选用户名）。
  Future<void> setToken(String token, [String? username]) async {
    await _storage.write(key: _tokenKey, value: token);
    if (username != null) {
      await _storage.write(key: _usernameKey, value: username);
    }
  }

  /// 清除令牌与用户名（登出 / 401 过期时使用）。
  Future<void> clearToken() async {
    await _storage.delete(key: _tokenKey);
    await _storage.delete(key: _usernameKey);
  }

  /// 是否已登录（存在有效令牌）。
  Future<bool> isLoggedIn() async => (await getToken())?.isNotEmpty ?? false;
}
