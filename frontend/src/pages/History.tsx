import React from "react";
import AppLayout from "@/components/layout/AppLayout";
import { HistoryScreen } from "@/features/history";

/** Who sang what, for a host. The page is chrome; HistoryScreen does the work. */
const HistoryPage: React.FC = () => (
  <AppLayout>
    <div>
      <h1 className="mb-6 text-2xl font-semibold text-foreground">History</h1>
      <HistoryScreen />
    </div>
  </AppLayout>
);

export default HistoryPage;
