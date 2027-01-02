import { Component, type ReactNode } from "react";
import { Button } from "./Button";
import { Notice } from "./Notice";

/** Shows a problem in one part of the page in its place, instead of an empty window. */
export class Caught extends Component<{ children: ReactNode }, { problem: string | null }> {
  override state = { problem: null };

  static getDerivedStateFromError(error: unknown) {
    return { problem: error instanceof Error ? error.message : String(error) };
  }

  override render() {
    if (this.state.problem === null) return this.props.children;
    return (
      <div className="page">
        <Notice
          kind="error"
          title="This page could not be shown"
          action={
            <Button size="sm" onClick={() => window.location.reload()}>
              Load it again
            </Button>
          }
        >
          Your data is not affected. Details: {this.state.problem}
        </Notice>
      </div>
    );
  }
}
