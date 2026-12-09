import type { ReactNode } from "react";
import { PageMenu } from "@/PageMenu";

type Props = {
  navigation: ReactNode;
  notice?: ReactNode;
  className?: string;
  children?: ReactNode;
};

export function PageLayout({
  navigation,
  notice,
  className = "",
  children,
}: Props) {
  return (
    <div className="page-layout">
      <div className="floating-menu">
        <PageMenu navigation={navigation} />
      </div>
      <main className={`page-main plain-main ${className}`}>
        {children}
        {notice && <div className="page-notice">{notice}</div>}
      </main>
    </div>
  );
}
