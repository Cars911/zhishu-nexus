import 'package:flutter/material.dart';

/// 视觉规范：沿用宣传站「深色科技底 + 南孚式暖橙活力点缀」。
class AppTheme {
  const AppTheme._();

  static const Color bg = Color(0xFF070B16);
  static const Color surface = Color(0xFF0B1224);
  static const Color brand = Color(0xFF6D8BFF); // 科技主色（青蓝）
  static const Color brand2 = Color(0xFF22D3EE); // 科技辅色（青）
  static const Color accent = Color(0xFFFF7A18); // 活力点缀（暖橙）
  static const Color ink = Color(0xFFEEF2FB);
  static const Color muted = Color(0xFF9AA6C4);

  static final Gradient brandGradient = const LinearGradient(
    colors: [brand, brand2],
  );
  static final Gradient warmGradient = const LinearGradient(
    colors: [accent, Color(0xFFFFB020)],
  );

  static final ThemeData dark = ThemeData(
    useMaterial3: true,
    brightness: Brightness.dark,
    scaffoldBackgroundColor: bg,
    colorScheme: const ColorScheme.dark(
      primary: brand,
      secondary: brand2,
      tertiary: accent,
      surface: surface,
    ),
    appBarTheme: const AppBarTheme(
      backgroundColor: Colors.transparent,
      elevation: 0,
      centerTitle: false,
    ),
    cardTheme: CardThemeData(
      color: surface,
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: const BorderSide(color: Colors.white10),
      ),
    ),
    elevatedButtonTheme: ElevatedButtonThemeData(
      style: ElevatedButton.styleFrom(
        backgroundColor: brand,
        foregroundColor: const Color(0xFF06101F),
        padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 14),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(999),
        ),
      ),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: surface,
      border: OutlineInputBorder(
        borderRadius: BorderRadius.circular(999),
        borderSide: BorderSide.none,
      ),
    ),
  );
}
