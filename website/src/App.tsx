import { Footer } from "./components/Footer";
import { Header } from "./components/Header";
import { Hero } from "./components/Hero";
import { Maintain } from "./components/Maintain";
import { Method } from "./components/Method";
import { Proof } from "./components/Proof";
import { TooltipProvider } from "./components/Tooltip";
import { Tracker } from "./components/Tracker";
import { LangProvider } from "./i18n";

export default function App() {
  return (
    <LangProvider>
      <TooltipProvider>
        <a className="skip-link" href="#tracker">
          Skip to tracker
        </a>
        <Header />
        <main>
          <Hero />
          <Tracker />
          <Proof />
          <Method />
          <Maintain />
        </main>
        <Footer />
      </TooltipProvider>
    </LangProvider>
  );
}
