# BoardVerse AI — Phase 1 Frontend Dashboard

**BoardVerse AI** is an AI-powered educational video-to-notes platform designed to convert whiteboard and tablet lecture videos into structured, chronological, downloadable PDF notes with confidence scores and user review.

> **Current Milestone: Phase 1 (Frontend Workspace Only)**  
> This phase delivers the responsive dark-theme SaaS dashboard, client-side validation, and local draft configuration. Backend video processing, OCR, and PDF generation will be built in Phase 2+.

## Tech Stack (Phase 1)

- **Next.js** (App Router)
- **React** & **TypeScript**
- **Tailwind CSS**
- **Lucide React**

## Getting Started (Windows 11 / PowerShell)

1. Navigate into the project directory:
   ```powershell
   cd boardverse-ai
   ```
2. Install dependencies (if not already installed):
   ```powershell
   npm.cmd install
   ```
3. Start the development server:
   ```powershell
   npm.cmd run dev
   ```
   *(Note: If PowerShell allows `npm` scripts on your machine, `npm run dev` also works. On Windows systems with default PowerShell execution policy, `npm.cmd run dev` works without changing system policies.)*
4. Open [http://localhost:3000](http://localhost:3000) in your browser.

## Available Scripts

- `npm.cmd run dev` — Start the Next.js development server
- `npm.cmd run lint` — Run ESLint checks
- `npm.cmd run build` — Create a production build and verify TypeScript types
- `npx.cmd tsc --noEmit` — Run TypeScript type-checking

## Project Structure

```text
boardverse-ai/
  src/
    app/
      globals.css
      layout.tsx
      page.tsx
    components/
      BoardVerseApp.tsx
      DashboardStats.tsx
      Header.tsx
      NewProjectForm.tsx
      ProcessingOptions.tsx
      ProjectCard.tsx
      SettingsSection.tsx
      Sidebar.tsx
      VideoUpload.tsx
      WorkflowSection.tsx
      YouTubeUrlInput.tsx
    lib/
      constants.ts
      storage.ts
      validation.ts
    types/
      project.ts
  public/
  package.json
  README.md
```
