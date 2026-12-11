import { useEffect, useRef, useState } from 'react';
import {
  Send, MessageSquare, Image as ImageIcon, Map, Search, Loader2,
  FileText, ScanText, AlertTriangle, X, Eraser,
} from 'lucide-react';
import {
  sendChat, detectIntent, generateImage, searchMap, searchWeb,
  generateEssay, getToken,
} from '../lib/api';
import './ApiTester.css';

type Endpoint = 'chat' | 'draw' | 'map' | 'search' | 'intent' | 'ocr' | 'essay';

interface TestResult {
  status: 'success' | 'error' | 'loading';
  data?: unknown;
  error?: string;
  imageUrl?: string;
}

interface EndpointMeta {
  id: Endpoint;
  label: string;
  icon: typeof MessageSquare;
  path: string;
}

const endpoints: EndpointMeta[] = [
  { id: 'chat', label: '聊天对话', icon: MessageSquare, path: '/v1/chat' },
  { id: 'draw', label: '画图生成', icon: ImageIcon, path: '/v1/draw' },
  { id: 'map', label: '地图导航', icon: Map, path: '/v1/map' },
  { id: 'search', label: '联网搜索', icon: Search, path: '/v1/search' },
  { id: 'intent', label: '意图识别', icon: ScanText, path: '/v1/intent' },
  { id: 'ocr', label: '图片识别（浏览器端）', icon: ImageIcon, path: 'Puter.js · ai.img2txt' },
  { id: 'essay', label: '作文生成', icon: FileText, path: '/v1/essay/generate' },
];

const PLACEHOLDERS: Record<Endpoint, string> = {
  chat: '输入要发送给 AI 的消息…',
  draw: '描述要生成的图片…',
  map: '输入地点或天气查询…',
  search: '输入搜索关键词…',
  intent: '输入文本进行意图识别…',
  ocr: '选择图片后在浏览器内识别，结果需人工校对…',
  essay: '输入作文题目或写作要求，例如“环境保护的重要性”…',
};

const ERROR_FALLBACK = '请求失败，请稍后重试';

export default function ApiTester() {
  const [active, setActive] = useState<Endpoint>('chat');
  const [input, setInput] = useState('');
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [result, setResult] = useState<TestResult | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const imageUrlRef = useRef<string | null>(null);

  // 释放上一次画图生成的 Object URL
  useEffect(() => () => {
    if (imageUrlRef.current) URL.revokeObjectURL(imageUrlRef.current);
  }, []);

  const resetResult = (nextImageUrl?: string) => {
    if (imageUrlRef.current) {
      URL.revokeObjectURL(imageUrlRef.current);
      imageUrlRef.current = null;
    }
    if (nextImageUrl) imageUrlRef.current = nextImageUrl;
  };

  const switchEndpoint = (id: Endpoint) => {
    if (id === active) return;
    setActive(id);
    setResult(null);
    setSelectedFile(null);
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const runTest = async () => {
    if (result?.status === 'loading') return;

    if (active !== 'ocr' && !input.trim()) return;
    if (active === 'ocr' && !selectedFile) {
      setResult({ status: 'error', error: '请先选择一张图片' });
      return;
    }

    setResult({ status: 'loading' });
    try {
      if (active === 'chat') {
        setResult({ status: 'success', data: await sendChat(input.trim()) });
      } else if (active === 'intent') {
        setResult({ status: 'success', data: await detectIntent(input.trim()) });
      } else if (active === 'draw') {
        const blob = await generateImage(input.trim());
        resetResult();
        const url = URL.createObjectURL(blob);
        imageUrlRef.current = url;
        setResult({ status: 'success', imageUrl: url });
      } else if (active === 'map') {
        setResult({ status: 'success', data: await searchMap(input.trim()) });
      } else if (active === 'search') {
        setResult({ status: 'success', data: await searchWeb(input.trim()) });
      } else if (active === 'essay') {
        setResult({ status: 'success', data: await generateEssay(input.trim(), '议论文', 600) });
      } else if (active === 'ocr' && selectedFile) {
        // OCR 改由 Puter.js 在浏览器端完成，不再向后端上传图片。
        // 识别本身不耗后端鉴权，但识别后的解析/总结接口需要登录，故提前拦截失效会话。
        if (!getToken()) {
          throw new Error('登录状态已失效，请重新登录后再使用图片识别与解析');
        }
        const puterAI = (window as unknown as {
          puter?: { ai?: { img2txt?: (file: File) => Promise<unknown> } }
        }).puter?.ai;
        if (typeof puterAI?.img2txt !== 'function') {
          throw new Error('OCR 组件尚未加载完成，请检查网络（js.puter.com）后刷新页面重试');
        }

        let raw: unknown;
        let ocrTimer: number | undefined;
        try {
          // 网络挂起时给出确定性超时，避免 loading 态永远不结束
          raw = await Promise.race([
            puterAI.img2txt(selectedFile),
            new Promise<never>((_, reject) => {
              ocrTimer = window.setTimeout(
                () => reject(new Error('OCR 请求超时')),
                30_000,
              );
            }),
          ]);
        } catch (ocrError) {
          const reason = ocrError instanceof Error ? ocrError.message : String(ocrError ?? '');
          if (/超时|timeout/i.test(reason)) {
            throw new Error('OCR 请求超时，请检查网络或稍后重试');
          }
          if (/network|fetch|offline|ECONN|ERR_/i.test(reason)) {
            throw new Error('OCR 服务网络请求失败，请检查网络或稍后重试');
          }
          throw new Error(`图片识别失败：${reason || '未知错误'}`);
        } finally {
          if (ocrTimer !== undefined) window.clearTimeout(ocrTimer);
        }

        const text = typeof raw === 'string'
          ? raw
          : raw && typeof raw === 'object' && typeof (raw as { text?: unknown }).text === 'string'
            ? (raw as { text: string }).text
            : '';
        if (!text.trim()) {
          throw new Error('没有识别到文字，请换一张更清晰的图片，或手动输入题目');
        }
        setResult({
          status: 'success',
          data: { ok: true, text: text.trim(), provider: 'Puter.js 浏览器端 OCR' },
        });
      }
    } catch (error) {
      setResult({ status: 'error', error: error instanceof Error ? error.message : ERROR_FALLBACK });
    }
  };

  const activeMeta = endpoints.find((endpoint) => endpoint.id === active) ?? endpoints[0];

  return (
    <div className="page api-tester">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">接口测试</h1>
          <p className="page-sub">直接向后端发起请求并查看原始响应，用于联调与排障。</p>
        </div>
      </div>

      <div className="tester-layout">
        <nav className="panel endpoint-list" aria-label="接口列表">
          <p className="endpoint-list-label">接口</p>
          {endpoints.map((endpoint) => {
            const Icon = endpoint.icon;
            const isActive = active === endpoint.id;
            return (
              <button
                type="button"
                key={endpoint.id}
                className={`endpoint-item${isActive ? ' active' : ''}`}
                onClick={() => switchEndpoint(endpoint.id)}
                aria-pressed={isActive}
              >
                <Icon size={16} aria-hidden="true" />
                <span className="endpoint-info">
                  <span className="endpoint-label">{endpoint.label}</span>
                  <span className="endpoint-path mono">{endpoint.path}</span>
                </span>
                <span className="badge badge-neutral endpoint-method">POST</span>
              </button>
            );
          })}
        </nav>

        <div className="tester-main">
          <section className="panel tester-input" aria-label="请求参数">
            <div className="panel-head">
              <h2 className="panel-title">
                <span className="badge badge-brand">POST</span>
                <code className="endpoint-url mono">{activeMeta.path}</code>
              </h2>
              <button
                type="button"
                className="btn btn-sm btn-quiet"
                onClick={() => { setInput(''); setResult(null); setSelectedFile(null); }}
              >
                <Eraser size={13} aria-hidden="true" />
                清空
              </button>
            </div>

            <div className="panel-body tester-input-body">
              {active === 'ocr' ? (
                <div className="upload-field">
                  <input
                    ref={fileInputRef}
                    id="tester-file"
                    type="file"
                    accept="image/*"
                    className="sr-only"
                    onChange={(e) => setSelectedFile(e.target.files?.[0] ?? null)}
                  />
                  <label className="upload-box" htmlFor="tester-file">
                    <ImageIcon size={20} aria-hidden="true" />
                    <span className="upload-title">
                      {selectedFile ? selectedFile.name : '选择图片'}
                    </span>
                    <span className="upload-hint">
                      {selectedFile
                        ? `${(selectedFile.size / 1024).toFixed(1)} KB · 点击可重新选择`
                        : '支持 JPG / PNG / WEBP'}
                    </span>
                  </label>
                  {selectedFile && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => {
                        setSelectedFile(null);
                        if (fileInputRef.current) fileInputRef.current.value = '';
                      }}
                    >
                      <X size={13} aria-hidden="true" />
                      移除图片
                    </button>
                  )}
                </div>
              ) : (
                <div className="field">
                  <label className="field-label" htmlFor="tester-input">请求内容</label>
                  <textarea
                    id="tester-input"
                    className="textarea tester-textarea"
                    placeholder={PLACEHOLDERS[active]}
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    rows={4}
                  />
                </div>
              )}

              <button
                type="button"
                className="btn btn-primary tester-send"
                onClick={runTest}
                disabled={
                  result?.status === 'loading'
                  || (active !== 'ocr' && !input.trim())
                  || (active === 'ocr' && !selectedFile)
                }
              >
                {result?.status === 'loading'
                  ? <Loader2 size={16} className="spin" aria-hidden="true" />
                  : <Send size={16} aria-hidden="true" />}
                {result?.status === 'loading' ? '请求中…' : '发送请求'}
              </button>
            </div>
          </section>

          <section className="panel tester-result" aria-label="响应结果">
            <div className="panel-head">
              <h2 className="panel-title">响应结果</h2>
              {result?.status === 'success' && <span className="badge badge-success">请求完成</span>}
              {result?.status === 'error' && <span className="badge badge-danger">请求失败</span>}
              {result?.status === 'loading' && <span className="badge badge-warning">请求中</span>}
            </div>

            <div className="result-body">
              {result?.status === 'loading' && (
                <div className="state">
                  <Loader2 size={22} className="spin" aria-hidden="true" />
                  正在等待响应…
                </div>
              )}

              {result?.status === 'success' && result.imageUrl && (
                <img src={result.imageUrl} alt="生成的图片" className="result-image" />
              )}

              {result?.status === 'success' && !result.imageUrl && (
                result.data === undefined
                  ? <div className="state">请求已完成，没有响应内容</div>
                  : <pre className="result-json mono">{JSON.stringify(result.data, null, 2)}</pre>
              )}

              {result?.status === 'error' && (
                <div className="state state-error">
                  <AlertTriangle size={18} aria-hidden="true" />
                  <span>{result.error}</span>
                </div>
              )}

              {!result && (
                <div className="state">
                  <Send size={18} aria-hidden="true" />
                  发送请求后，这里会显示响应内容
                </div>
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
