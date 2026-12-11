import { useCallback, useEffect, useState } from 'react';
import { Check, ClipboardList, RefreshCw, Users } from 'lucide-react';
import {
  adminRecruitmentApplications,
  updateRecruitmentApplicationStatus,
  type RecruitmentApplication,
} from '../lib/api';
import './Recruitment.css';

function formatTime(timestamp: number): string {
  const date = new Date(timestamp * 1000);
  if (Number.isNaN(date.getTime())) return '-';
  return date.toLocaleString('zh-CN', { hour12: false });
}

export default function Recruitment() {
  const [applications, setApplications] = useState<RecruitmentApplication[]>([]);
  const [total, setTotal] = useState(0);
  const [newCount, setNewCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [updatingId, setUpdatingId] = useState<number | null>(null);

  const loadApplications = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const response = await adminRecruitmentApplications();
      setApplications(response.applications ?? []);
      setTotal(response.total ?? 0);
      setNewCount(response.new_count ?? 0);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : '招聘报名加载失败，请稍后重试');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadApplications();
  }, [loadApplications]);

  const markReviewed = async (application: RecruitmentApplication) => {
    setUpdatingId(application.id);
    setError(null);
    try {
      await updateRecruitmentApplicationStatus(application.id, 'reviewed');
      setApplications((current) => current.map((item) => (
        item.id === application.id ? { ...item, status: 'reviewed' } : item
      )));
      setNewCount((current) => Math.max(0, current - 1));
    } catch (updateError) {
      setError(updateError instanceof Error ? updateError.message : '更新报名状态失败，请重试');
    } finally {
      setUpdatingId(null);
    }
  };

  return (
    <div className="page recruitment-page">
      <div className="page-head">
        <div className="page-head-main">
          <h1 className="page-title">招聘报名</h1>
          <p className="page-sub">查看官网提交的部门意向，报名资料仅管理员可见。</p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" onClick={() => void loadApplications()} disabled={loading}>
            <RefreshCw size={14} className={loading ? 'spin' : ''} aria-hidden="true" />
            刷新
          </button>
        </div>
      </div>

      <div className="recruitment-summary">
        <div className="panel recruitment-stat">
          <span className="recruitment-stat-icon"><ClipboardList size={18} aria-hidden="true" /></span>
          <div><strong>{total}</strong><span>累计报名</span></div>
        </div>
        <div className="panel recruitment-stat recruitment-stat-new">
          <span className="recruitment-stat-icon"><Users size={18} aria-hidden="true" /></span>
          <div><strong>{newCount}</strong><span>待查看</span></div>
        </div>
      </div>

      {error && <div className="recruitment-error" role="alert">{error}</div>}

      <section className="panel recruitment-panel" aria-label="报名记录">
        <div className="panel-head">
          <h2 className="panel-title">报名记录</h2>
          <span className="panel-meta">最近提交的报名优先显示</span>
        </div>
        {loading ? (
          <div className="recruitment-empty" role="status">正在加载报名记录…</div>
        ) : applications.length === 0 ? (
          <div className="recruitment-empty">还没有新的报名信息。</div>
        ) : (
          <div className="recruitment-list">
            {applications.map((application) => (
              <article className={`recruitment-item${application.status === 'new' ? ' is-new' : ''}`} key={application.id}>
                <div className="recruitment-item-main">
                  <div className="recruitment-applicant">
                    <strong>{application.name}</strong>
                    <span className={`recruitment-status ${application.status === 'new' ? 'status-new' : 'status-reviewed'}`}>
                      {application.status === 'new' ? '待查看' : '已查看'}
                    </span>
                  </div>
                  <span className="recruitment-department">{application.department}</span>
                  <time className="recruitment-time" dateTime={new Date(application.created_at * 1000).toISOString()}>
                    {formatTime(application.created_at)}
                  </time>
                </div>
                {application.status === 'new' && (
                  <button
                    className="btn recruitment-review"
                    type="button"
                    onClick={() => void markReviewed(application)}
                    disabled={updatingId === application.id}
                  >
                    <Check size={14} aria-hidden="true" />
                    {updatingId === application.id ? '保存中…' : '标记已查看'}
                  </button>
                )}
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
