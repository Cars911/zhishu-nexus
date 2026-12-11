import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';

import '../config/publishers.dart';
import '../theme/app_theme.dart';

/// 出版社官网展示页：应用内 WebView 嵌入。
///
/// 平台说明：
/// - Web / Android / iOS：webview_flutter 原生支持，应用内嵌入显示。
/// - Windows / Linux / macOS 桌面端：webview_flutter 暂不支持，
///   自动改为调用系统浏览器打开，并提示用户。
/// - 若站点设了 X-Frame-Options 拒绝被内嵌（部分出版社站点会），
///   加载失败会提示“用系统浏览器打开”。
class PublisherWebViewScreen extends StatefulWidget {
  final Publisher publisher;

  const PublisherWebViewScreen({super.key, required this.publisher});

  @override
  State<PublisherWebViewScreen> createState() => _PublisherWebViewScreenState();
}

class _PublisherWebViewScreenState extends State<PublisherWebViewScreen> {
  late final WebViewController _controller;
  bool _loading = true;
  bool _failed = false;

  /// webview_flutter 官方支持 Web / Android / iOS；桌面端不支持。
  static bool get _inAppSupported {
    if (kIsWeb) return true;
    switch (defaultTargetPlatform) {
      case TargetPlatform.android:
      case TargetPlatform.iOS:
        return true;
      default:
        return false;
    }
  }

  @override
  void initState() {
    super.initState();
    if (_inAppSupported) {
      _controller = WebViewController()
        ..setJavaScriptMode(JavaScriptMode.unrestricted)
        ..setNavigationDelegate(
          NavigationDelegate(
            onProgress: (int p) {
              if (p >= 100 && mounted) setState(() => _loading = false);
            },
            onPageStarted: (_) {
              if (mounted) setState(() => _failed = false);
            },
            onPageFinished: (_) {
              if (mounted) setState(() => _loading = false);
            },
            onWebResourceError: (_) {
              if (mounted) setState(() {
                _loading = false;
                _failed = true;
              });
            },
          ),
        )
        ..loadRequest(Uri.parse(widget.publisher.url));
    } else {
      // 桌面端不支持应用内 WebView，直接交给系统浏览器。
      _openExternal();
    }
  }

  Future<void> _openExternal() async {
    final Uri uri = Uri.parse(widget.publisher.url);
    if (!await launchUrl(uri, mode: LaunchMode.externalApplication)) {
      if (mounted) setState(() => _failed = true);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: Text(widget.publisher.name),
        actions: <Widget>[
          if (_inAppSupported) ...<Widget>[
            IconButton(
              icon: const Icon(Icons.refresh),
              tooltip: '刷新',
              onPressed: () => _controller.reload(),
            ),
            IconButton(
              icon: const Icon(Icons.open_in_browser),
              tooltip: '在浏览器打开',
              onPressed: _openExternal,
            ),
          ] else
            IconButton(
              icon: const Icon(Icons.open_in_browser),
              tooltip: '重新打开',
              onPressed: _openExternal,
            ),
        ],
      ),
      body: !_inAppSupported
          ? _desktopFallback()
          : Stack(
              children: <Widget>[
                WebViewWidget(controller: _controller),
                if (_loading)
                  const LinearProgressIndicator(minHeight: 2),
                if (_failed)
                  Center(
                    child: Container(
                      margin: const EdgeInsets.all(24),
                      padding: const EdgeInsets.all(20),
                      decoration: BoxDecoration(
                        color: AppTheme.surface,
                        borderRadius: BorderRadius.circular(16),
                        border: Border.all(color: Colors.white12),
                      ),
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        children: <Widget>[
                          const Text(
                            '该站点限制了在应用内嵌入显示',
                            style: TextStyle(color: AppTheme.ink),
                          ),
                          const SizedBox(height: 12),
                          ElevatedButton.icon(
                            onPressed: _openExternal,
                            icon: const Icon(Icons.open_in_browser),
                            label: const Text('用系统浏览器打开'),
                          ),
                        ],
                      ),
                    ),
                  ),
              ],
            ),
    );
  }

  Widget _desktopFallback() => Center(
        child: Container(
          margin: const EdgeInsets.all(24),
          padding: const EdgeInsets.all(24),
          decoration: BoxDecoration(
            color: AppTheme.surface,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: Colors.white12),
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Icon(Icons.open_in_browser, size: 40, color: widget.publisher.accent),
              const SizedBox(height: 12),
              Text(
                '${widget.publisher.name} 官网',
                style: const TextStyle(
                  fontSize: 16,
                  fontWeight: FontWeight.bold,
                  color: AppTheme.ink,
                ),
              ),
              const SizedBox(height: 8),
              const Text(
                '当前桌面端暂不支持应用内网页，已为你打开系统浏览器。',
                style: TextStyle(color: AppTheme.muted),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 16),
              ElevatedButton.icon(
                onPressed: _openExternal,
                icon: const Icon(Icons.open_in_browser),
                label: const Text('重新打开'),
              ),
            ],
          ),
        ),
      );
}
