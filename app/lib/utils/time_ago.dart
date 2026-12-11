/// 轻量相对时间（避免引入 intl 依赖）。
String timeAgo(DateTime t) {
  final Duration d = DateTime.now().difference(t);
  if (d.inMinutes < 1) return '刚刚';
  if (d.inMinutes < 60) return '${d.inMinutes}分钟前';
  if (d.inHours < 24) return '${d.inHours}小时前';
  return '${d.inDays}天前';
}
