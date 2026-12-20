import '@fontsource-variable/manrope';
import '@fontsource-variable/ibm-plex-sans';
import './styles.css';

export const metadata = {
  title: 'AutomationAgentic · Test automation',
  description: 'Review repository conventions and turn test cases into pull requests.',
};

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
