import 'package:flutter/material.dart';

import '../models/conversation.dart';
import '../services/chat_store.dart';
import '../theme/app_theme.dart';
import '../utils/responsive.dart';
import '../widgets/chat_screen.dart';
import '../widgets/conversation_list.dart';
import 'exercise_solution_zone_screen.dart';
import 'settings_screen.dart';

class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key});

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  final ChatStore _store = ChatStore();
  int _page = 0;
  String? _selectedId;

  @override
  void initState() {
    super.initState();
    _store.onChanged = () => setState(() {});
    _store.onError = (String msg) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(msg)),
      );
    };
    _store.onLoadError = (String msg) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(msg)),
      );
    };
    _store.load();
  }

  void _select(String id) => setState(() => _selectedId = id);
  void _deselect() => setState(() => _selectedId = null);
  void _send(String text) {
    if (_selectedId != null) _store.send(_selectedId!, text);
  }

  @override
  Widget build(BuildContext context) {
    final bool wide = isWide(context);
    final Widget body = _page == 0
        ? _ChatArea(
            store: _store,
            selectedId: _selectedId,
            onSelect: _select,
            onSend: _send,
            onDeselect: _deselect,
          )
        : _page == 1
            ? const ExerciseSolutionZoneScreen()
            : const SettingsScreen();

    if (wide) {
      return Scaffold(
        body: Row(
          children: <Widget>[
            NavigationRail(
              extended: screenTypeOf(context) == ScreenType.desktop,
              selectedIndex: _page,
              onDestinationSelected: (int i) => setState(() => _page = i),
              destinations: const <NavigationRailDestination>[
                NavigationRailDestination(
                  icon: Icon(Icons.chat_bubble_outline),
                  label: Text('对话'),
                ),
                NavigationRailDestination(
                  icon: Icon(Icons.auto_stories_outlined),
                  label: Text('习题解析'),
                ),
                NavigationRailDestination(
                  icon: Icon(Icons.settings_outlined),
                  label: Text('设置'),
                ),
              ],
            ),
            const VerticalDivider(width: 1, thickness: 1),
            Expanded(child: body),
          ],
        ),
      );
    }

    return Scaffold(
      appBar: AppBar(
        title: Text(
          _page == 0
              ? '智枢 Ai Chat'
              : _page == 1
                  ? '习题解析专区'
                  : '设置',
        ),
      ),
      drawer: Drawer(
        child: ListView(
          children: <Widget>[
            const DrawerHeader(
              child: Text('智枢 Ai Chat',
                  style: TextStyle(fontSize: 18, fontWeight: FontWeight.bold)),
            ),
            ListTile(
              leading: const Icon(Icons.chat_bubble_outline),
              title: const Text('对话'),
              selected: _page == 0,
              onTap: () {
                setState(() => _page = 0);
                Navigator.pop(context);
              },
            ),
            ListTile(
              leading: const Icon(Icons.auto_stories_outlined),
              title: const Text('习题解析'),
              selected: _page == 1,
              onTap: () {
                setState(() => _page = 1);
                Navigator.pop(context);
              },
            ),
            ListTile(
              leading: const Icon(Icons.settings_outlined),
              title: const Text('设置'),
              selected: _page == 2,
              onTap: () {
                setState(() => _page = 2);
                Navigator.pop(context);
              },
            ),
          ],
        ),
      ),
      body: body,
    );
  }
}

class _ChatArea extends StatelessWidget {
  final ChatStore store;
  final String? selectedId;
  final ValueChanged<String> onSelect;
  final ValueChanged<String> onSend;
  final VoidCallback onDeselect;

  const _ChatArea({
    required this.store,
    required this.selectedId,
    required this.onSelect,
    required this.onSend,
    required this.onDeselect,
  });

  @override
  Widget build(BuildContext context) {
    final List<Conversation> conversations = store.conversations;

    if (store.state == LoadState.loading && conversations.isEmpty) {
      return const Center(child: CircularProgressIndicator());
    }
    if (store.state == LoadState.error) {
      return Center(
        child: Column(
          mainAxisAlignment: MainAxisAlignment.center,
          children: <Widget>[
            Text('加载失败：${store.errorMessage ?? ""}',
                style: const TextStyle(color: AppTheme.muted)),
            const SizedBox(height: 12),
            ElevatedButton(
              onPressed: () => store.load(),
              child: const Text('重试'),
            ),
          ],
        ),
      );
    }
    if (conversations.isEmpty) {
      return const Center(
        child: Text('暂无对话', style: TextStyle(color: AppTheme.muted)),
      );
    }

    final bool wide = isWide(context);
    final Widget list = ConversationList(
      conversations: conversations,
      selectedId: selectedId,
      onSelect: onSelect,
    );

    if (selectedId == null) {
      return wide
          ? Row(children: <Widget>[
              Expanded(child: list),
              const Expanded(child: _Welcome()),
            ])
          : list;
    }

    final Conversation conv = conversations.firstWhere(
      (Conversation c) => c.id == selectedId,
      orElse: () => conversations.first,
    );
    final Widget chat = ChatScreen(
      conversation: conv,
      onSend: onSend,
      onBack: wide ? null : onDeselect,
      isStreaming: store.isStreaming,
    );

    if (wide) {
      return Row(
        children: <Widget>[
          Expanded(child: list),
          const VerticalDivider(width: 1, thickness: 1),
          Expanded(flex: 2, child: chat),
        ],
      );
    }
    return chat;
  }
}

class _Welcome extends StatelessWidget {
  const _Welcome();

  @override
  Widget build(BuildContext context) {
    return const Center(
      child: Column(
        mainAxisAlignment: MainAxisAlignment.center,
        children: <Widget>[
          Icon(Icons.chat_bubble_outline, size: 56, color: AppTheme.brand2),
          SizedBox(height: 12),
          Text('选择一个对话开始', style: TextStyle(color: AppTheme.muted)),
        ],
      ),
    );
  }
}
