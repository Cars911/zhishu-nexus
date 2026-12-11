import 'package:flutter/material.dart';

/// 习题解析专区：出版社配置。
///
/// 要增删出版社或改网址，只改下面这个 [publishers] 列表即可，无需改动其它代码。
/// 每条记录：名称、官网地址、学段/类型标签、一句话简介、主题强调色。
class Publisher {
  final String name;
  final String url;
  final String tag;
  final String? note;
  final Color accent;

  const Publisher({
    required this.name,
    required this.url,
    required this.tag,
    this.note,
    required this.accent,
  });
}

const List<Publisher> publishers = <Publisher>[
  Publisher(
    name: '人民教育出版社',
    url: 'https://www.pep.com.cn/',
    tag: '基础教育',
    note: '人教版教材与配套资源（含教材电子版）',
    accent: Color(0xFF6D8BFF),
  ),
  Publisher(
    name: '外语教学与研究出版社',
    url: 'https://www.fltrp.com/',
    tag: '外语 / 基础',
    note: '外研社（英语等外语教材与资源）',
    accent: Color(0xFF22D3EE),
  ),
  Publisher(
    name: '北京师范大学出版社',
    url: 'http://www.bnup.com/',
    tag: '基础教育',
    note: '北师大版教材与教辅资源',
    accent: Color(0xFFFF7A18),
  ),
  Publisher(
    name: '华东师范大学出版社',
    url: 'http://www.ecnupress.com.cn/',
    tag: '基础教育',
    note: '华师大版教材与教辅资源',
    accent: Color(0xFF34D399),
  ),
  Publisher(
    name: '高等教育出版社',
    url: 'https://www.hep.com.cn/',
    tag: '高等教育',
    note: '高教社教材与配套资源（高教书苑）',
    accent: Color(0xFFA78BFA),
  ),
  Publisher(
    name: '清华大学出版社',
    url: 'https://www.tup.com.cn/',
    tag: '高等教育',
    note: '清华教材与配套资源',
    accent: Color(0xFFF472B6),
  ),
  Publisher(
    name: '人民邮电出版社',
    url: 'https://www.ptpress.com.cn/',
    tag: '高教 / IT',
    note: '邮电与计算机类教材资源',
    accent: Color(0xFFFFB020),
  ),
  Publisher(
    name: '电子工业出版社',
    url: 'https://www.phei.com.cn/',
    tag: '高教 / IT',
    note: '电子工业类教材与资源',
    accent: Color(0xFF60A5FA),
  ),
];

// 如需补充，可参考以下官方网址（取消注释并填入即可）：
// 科学出版社        https://www.sciencep.com/
// 机械工业出版社     http://www.cmpbook.com/
// 北京大学出版社     https://www.pup.cn/
// 上海外语教育出版社 http://www.sflep.com/
