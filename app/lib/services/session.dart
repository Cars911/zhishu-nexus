import 'package:flutter/material.dart';

import '../screens/login_screen.dart';
import 'auth_service.dart';

/// 全局导航 key：用于在无 BuildContext 的回调（如 401 拦截）中跳转页面。
final GlobalKey<NavigatorState> navigatorKey = GlobalKey<NavigatorState>();

/// 401 / 未登录统一处理：清空 token → 提示 → 跳登录页。
Future<void> handleUnauthorized() async {
  await AuthService().clearToken();
  final BuildContext? context = navigatorKey.currentContext;
  if (context != null) {
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('登录已过期，请重新登录')),
    );
  }
  navigatorKey.currentState?.pushAndRemoveUntil(
    MaterialPageRoute<void>(builder: (_) => const LoginScreen()),
    (_) => false,
  );
}
