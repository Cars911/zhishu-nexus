import 'package:flutter/material.dart';

import '../config/publishers.dart';
import '../theme/app_theme.dart';
import 'publisher_webview_screen.dart';

/// 习题解析专区：出版社列表。点击卡片直接进入对应官网（应用内 WebView）。
class ExerciseSolutionZoneScreen extends StatelessWidget {
  const ExerciseSolutionZoneScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final double width = MediaQuery.of(context).size.width;
    final int columns = width >= 1000
        ? 3
        : width >= 640
            ? 2
            : 1;

    return Scaffold(
      appBar: AppBar(title: const Text('习题解析专区')),
      body: ListView(
        padding: const EdgeInsets.all(20),
        children: <Widget>[
          Text(
            '选择出版社，直达官方资源站',
            style: Theme.of(context)
                .textTheme
                .titleMedium
                ?.copyWith(color: AppTheme.muted),
          ),
          const SizedBox(height: 16),
          GridView.builder(
            shrinkWrap: true,
            physics: const NeverScrollableScrollPhysics(),
            gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
              crossAxisCount: columns,
              crossAxisSpacing: 16,
              mainAxisSpacing: 16,
              childAspectRatio: 2.8,
            ),
            itemCount: publishers.length,
            itemBuilder: (BuildContext context, int index) =>
                _PublisherCard(publisher: publishers[index]),
          ),
        ],
      ),
    );
  }
}

class _PublisherCard extends StatelessWidget {
  final Publisher publisher;

  const _PublisherCard({required this.publisher});

  @override
  Widget build(BuildContext context) {
    final Publisher p = publisher;
    return Card(
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: () => Navigator.of(context).push(
          MaterialPageRoute<void>(
            builder: (_) => PublisherWebViewScreen(publisher: p),
          ),
        ),
        child: Container(
          decoration: BoxDecoration(
            border: Border(left: BorderSide(color: p.accent, width: 4)),
          ),
          padding: const EdgeInsets.all(16),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Row(
                children: <Widget>[
                  Expanded(
                    child: Text(
                      p.name,
                      style: const TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.bold,
                        color: AppTheme.ink,
                      ),
                    ),
                  ),
                  Container(
                    padding:
                        const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                    decoration: BoxDecoration(
                      color: p.accent.withValues(alpha: 0.15),
                      borderRadius: BorderRadius.circular(999),
                    ),
                    child: Text(
                      p.tag,
                      style: TextStyle(fontSize: 11, color: p.accent),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 6),
              Text(
                p.note ?? p.url,
                style: const TextStyle(fontSize: 12, color: AppTheme.muted),
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
              const Spacer(),
              Row(
                children: <Widget>[
                  Icon(Icons.open_in_new, size: 14, color: p.accent),
                  const SizedBox(width: 4),
                  Text(
                    '进入官网',
                    style: TextStyle(fontSize: 12, color: p.accent),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
