import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';

interface DashboardChartProps {
  data: { user_id: string; msg_count: number }[];
}

const truncateUser = (value: string) => (value.length > 12 ? `${value.slice(0, 12)}…` : value);

export default function DashboardChart({ data }: DashboardChartProps) {
  return (
    <div className="chart-wrap">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart
          data={data}
          layout="vertical"
          margin={{ top: 4, right: 16, left: 0, bottom: 0 }}
          barCategoryGap={6}
        >
          <CartesianGrid stroke="#EDF0F5" horizontal={false} />
          <XAxis
            type="number"
            allowDecimals={false}
            tick={{ fill: '#8B91A0', fontSize: 11 }}
            axisLine={{ stroke: '#E5E8EF' }}
            tickLine={false}
          />
          <YAxis
            type="category"
            dataKey="user_id"
            width={92}
            tick={{ fill: '#555B68', fontSize: 11 }}
            tickFormatter={truncateUser}
            axisLine={false}
            tickLine={false}
          />
          <Tooltip
            cursor={{ fill: 'rgba(77, 107, 254, 0.05)' }}
            contentStyle={{
              borderRadius: 10,
              border: '1px solid #E5E8EF',
              boxShadow: '0 4px 16px rgba(16,24,40,.08)',
              fontSize: 12,
              color: '#1B1E24',
            }}
            labelStyle={{ color: '#555B68', marginBottom: 2 }}
            formatter={(value) => [`${Number(value).toLocaleString()} 条`, '消息数']}
          />
          <Bar
            dataKey="msg_count"
            name="消息数"
            fill="#4D6BFE"
            radius={[0, 4, 4, 0]}
            maxBarSize={18}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
