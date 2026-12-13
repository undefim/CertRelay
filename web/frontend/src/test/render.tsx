import { render } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { ThemeProvider } from "../components/ThemeProvider";
import { LocaleProvider } from "../components/LocaleProvider";
import { TooltipProvider } from "../components/ui/tooltip";
import { AuthProvider } from "../components/AuthProvider";

/** Render one page at a route with the providers the console wraps every page in. */
export function renderPage(element: React.ReactNode, { path = "/", url = "/" } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0 } } });
  const router = createMemoryRouter([{ path, element: <AuthProvider>{element}</AuthProvider> }], {
    initialEntries: [url],
  });
  const view = render(
    <ThemeProvider defaultTheme="light" storageKey="test-theme">
      <QueryClientProvider client={client}>
        <LocaleProvider>
          <TooltipProvider>
            <RouterProvider router={router} />
          </TooltipProvider>
        </LocaleProvider>
      </QueryClientProvider>
    </ThemeProvider>,
  );
  return { ...view, client };
}
