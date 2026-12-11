import 'package:flutter/material.dart';

/// 多端适配：按宽度区分手机 / 平板 / 桌面。
enum ScreenType { mobile, tablet, desktop }

ScreenType screenTypeOf(BuildContext context) {
  final double w = MediaQuery.of(context).size.width;
  if (w >= 1024) return ScreenType.desktop;
  if (w >= 600) return ScreenType.tablet;
  return ScreenType.mobile;
}

/// 平板及以上视为「宽屏」，启用双栏 master-detail。
bool isWide(BuildContext context) => screenTypeOf(context) != ScreenType.mobile;
