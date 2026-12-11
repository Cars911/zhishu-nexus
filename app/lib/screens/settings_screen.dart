import 'package:flutter/material.dart';

import '../config/app_config.dart';
import '../services/auth_service.dart';
import 'login_screen.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key});

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  bool _loggedIn = false;

  @override
  void initState() {
    super.initState();
    _refresh();
  }

  Future<void> _refresh() async {
    final String? token = await AuthService().getToken();
    if (mounted) {
      setState(() => _loggedIn = token != null && token.isNotEmpty);
    }
  }

  Future<void> _logout() async {
    await AuthService().logout();
    if (!mounted) return;
    Navigator.of(context).pushReplacement(
      MaterialPageRoute<void>(builder: (_) => const LoginScreen()),
    );
  }

  @override
  Widget build(BuildContext context) {
    return ListView(
      padding: const EdgeInsets.all(20),
      children: <Widget>[
        const Text('设置',
            style: TextStyle(fontSize: 22, fontWeight: FontWeight.bold)),
        const SizedBox(height: 12),
        ListTile(
          leading: const Icon(Icons.link),
          title: const Text('后端地址'),
          subtitle: Text(AppConfig.apiBaseUrl),
        ),
        const ListTile(
          leading: Icon(Icons.storage),
          title: Text('数据源'),
          subtitle: Text('真实后端（演示数据已关闭）'),
        ),
        ListTile(
          leading: const Icon(Icons.vpn_key),
          title: const Text('登录状态'),
          subtitle: Text(_loggedIn ? '已登录' : '未登录'),
        ),
        const Divider(),
        const ListTile(
          leading: Icon(Icons.info_outline),
          title: Text('智枢 Ai Chat'),
          subtitle: Text('多端应用 · v0.1.0'),
        ),
        const SizedBox(height: 12),
        SizedBox(
          width: double.infinity,
          child: ElevatedButton.icon(
            onPressed: _logout,
            icon: const Icon(Icons.logout),
            label: const Text('退出登录'),
          ),
        ),
      ],
    );
  }
}
