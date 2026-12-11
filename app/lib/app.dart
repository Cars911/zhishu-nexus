import 'package:flutter/material.dart';

import 'services/session.dart';
import 'screens/splash_screen.dart';
import 'theme/app_theme.dart';

class AiChatApp extends StatelessWidget {
  const AiChatApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: '智枢 Ai Chat',
      theme: AppTheme.dark,
      navigatorKey: navigatorKey,
      home: const SplashScreen(),
      debugShowCheckedModeBanner: false,
    );
  }
}
