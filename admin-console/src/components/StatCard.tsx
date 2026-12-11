import { TrendingUp, TrendingDown } from 'lucide-react';
import './StatCard.css';

interface StatCardProps {
  label: string;
  value: string | number;
  change?: number;
  icon?: React.ReactNode;
  accent?: 'blue' | 'green' | 'success' | 'warning';
}

export default function StatCard({ label, value, change, icon, accent = 'blue' }: StatCardProps) {
  const isPositive = (change ?? 0) >= 0;

  return (
    <div className={`stat-card accent-${accent}`}>
      <div className="stat-card-header">
        <span className="stat-label">{label}</span>
        {icon && <div className="stat-icon">{icon}</div>}
      </div>
      <div className="stat-value">{value}</div>
      {change !== undefined && (
        <div className={`stat-change ${isPositive ? 'up' : 'down'}`}>
          {isPositive ? <TrendingUp size={13} /> : <TrendingDown size={13} />}
          <span>{Math.abs(change)}% vs last week</span>
        </div>
      )}
    </div>
  );
}
