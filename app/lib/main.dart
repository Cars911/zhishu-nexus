import 'package:flutter/material.dart';

import 'app.dart';
import 'services/api_client.dart';
import 'services/auth_service.dart';
import 'services/session.dart';

void main() {
  // 全局配置：Dio 拦截器统一取 token，401 时清空并跳登录页。
  ApiClient().configure(
    getToken: () => AuthService().getToken(),
    onUnauthorized: handleUnauthorized,
  );
  runApp(const AiChatApp());
}
