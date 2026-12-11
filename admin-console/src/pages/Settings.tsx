import { useCallback, useEffect, useState } from 'react';
import { Cpu, Globe, RefreshCw, ShieldCheck, Server, Info } from 'lucide-react';
import { fetchHealth } from '../lib/api';
import './Settings.css';

interface HealthInfo {
  status?: string;
  version?: string;
  service?: string;
  features?: string[];
}

export default function Settings() {
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);

  const check = useCallback(async () => {
    setChecking(true);
    const data = await fetchHealth();
    setHealth(data as HealthInfo | null);
    setCheckedAt(new Date());
    setChecking(false);
  }, []);

  useEffect(() => {
    void check();
  }, [check]);

  const online = !!(health?.status && health.status.toLowerCase() !== 'down');

  return (
    <div className="page settings-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">系统设置</h1>
          <p className="page-sub">查看网关运行状态与配置边界；敏感配置由服务端环境变量管理。</p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" onClick={check} disabled={checking}>
            <RefreshCw size={14} className={checking ? 'spin' : ''} aria-hidden="true" />
            重新检测
          </button>
        </div>
      </div>

      <section className="panel settings-section">
        <div className="panel-head">
          <h2 className="panel-title"><Server size={15} aria-hidden="true" /> 服务信息</h2>
          <span className="panel-meta">
            {checkedAt ? `检测于 ${checkedAt.toLocaleTimeString('zh-CN', { hour12: false })}` : '检测中'}
          </span>
        </div>
        <dl className="settings-list">
          <div className="settings-row">
            <dt>网关地址</dt>
            <dd className="mono">{window.location.origin}/v1</dd>
          </div>
          <div className="settings-row">
            <dt>健康状态</dt>
            <dd>
              <span className={`badge ${online ? 'badge-success' : 'badge-danger'}`}>
                {health?.status ?? '不可用'}
              </span>
            </dd>
          </div>
          <div className="settings-row">
            <dt>服务版本</dt>
            <dd className="mono">{health?.version ?? '-'}</dd>
          </div>
          <div className="settings-row">
            <dt>服务名</dt>
            <dd className="mono">{health?.service ?? '-'}</dd>
          </div>
          {Array.isArray(health?.features) && health.features.length > 0 && (
            <div className="settings-row">
              <dt>启用能力</dt>
              <dd className="settings-tags">
                {health.features.map((feature) => (
                  <span className="badge badge-neutral" key={feature}>{feature}</span>
                ))}
              </dd>
            </div>
          )}
        </dl>
      </section>

      <div className="settings-grid">
        <section className="panel settings-section">
          <div className="panel-head">
            <h2 className="panel-title"><ShieldCheck size={15} aria-hidden="true" /> 登录与权限</h2>
          </div>
          <dl className="settings-list">
            <div className="settings-row">
              <dt>会话方式</dt>
              <dd>JWT Bearer Token，存储在浏览器 localStorage</dd>
            </div>
            <div className="settings-row">
              <dt>管理员登录</dt>
              <dd>需额外填写 16 位管理员验证码</dd>
            </div>
            <div className="settings-row">
              <dt>会话过期</dt>
              <dd>接口返回 401 时自动清理会话并跳转登录页</dd>
            </div>
            <div className="settings-row">
              <dt>登录限流</dt>
              <dd>同一 IP 60 秒内最多 10 次尝试</dd>
            </div>
          </dl>
        </section>

        <section className="panel settings-section">
          <div className="panel-head">
            <h2 className="panel-title"><Cpu size={15} aria-hidden="true" /> 配置边界</h2>
          </div>
          <div className="settings-note">
            <Info size={15} aria-hidden="true" />
            <p>
              API 密钥、模型服务地址与网关端口等配置由后端
              <code> ai-backend/.env </code>
              管理，控制台不读取、不展示明文凭据。修改配置后重启后端服务生效。
            </p>
          </div>
          <dl className="settings-list">
            <div className="settings-row">
              <dt>配置文件</dt>
              <dd className="mono">ai-backend/.env</dd>
            </div>
            <div className="settings-row">
              <dt>前端请求</dt>
              <dd className="mono">同源代理 /v1 → 127.0.0.1:8000</dd>
            </div>
          </dl>
        </section>
      </div>

      <section className="panel settings-section">
        <div className="panel-head">
          <h2 className="panel-title"><Globe size={15} aria-hidden="true" /> 说明</h2>
        </div>
        <p className="settings-paragraph">
          本页仅用于查看运行状态。为安全起见，请勿在浏览器端保存或粘贴任何 API 密钥；
          如需更换密钥，请在服务端环境变量中修改并重启网关。
        </p>
      </section>
    </div>
  );
}
