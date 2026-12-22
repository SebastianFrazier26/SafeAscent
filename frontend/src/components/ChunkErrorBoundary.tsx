import { Component, type ReactNode } from 'react';
import { Button, Dialog, DialogActions, DialogContent, DialogTitle, Typography } from '@mui/material';

type Props = { children: ReactNode; open: boolean; onRetry: () => void; onClose: () => void };
type State = { failed: boolean; retryPending: boolean; wasOpen: boolean };

// A lazy chunk fails to load when the network drops or, after a deploy, when an open tab asks
// for the previous build's hashed file (404). Without this the whole app unmounts.
// React.lazy rethrows a rejected import on every render, so the failed children are never
// rendered again: closed, this renders nothing; the next open (or Try again) first asks the
// parent for a fresh lazy component (onRetry) and renders nothing until that has happened.
export default class ChunkErrorBoundary extends Component<Props, State> {
  state: State = { failed: false, retryPending: false, wasOpen: this.props.open };

  static getDerivedStateFromError(): Partial<State> {
    return { failed: true };
  }

  static getDerivedStateFromProps(props: Props, state: State): Partial<State> | null {
    const reopened = props.open && !state.wasOpen;
    if (reopened && state.failed) return { failed: false, retryPending: true, wasOpen: true };
    return props.open === state.wasOpen ? null : { wasOpen: props.open };
  }

  componentDidUpdate(): void {
    if (this.state.retryPending) {
      this.props.onRetry();
      this.setState({ retryPending: false });
    }
  }

  private retry = () => this.setState({ failed: false, retryPending: true });

  render() {
    if (this.state.retryPending) return null;
    if (!this.state.failed) return this.props.children;
    if (!this.props.open) return null;
    return (
      <Dialog open onClose={this.props.onClose} aria-labelledby="chunk-error-title">
        <DialogTitle id="chunk-error-title">Couldn&apos;t load route details</DialogTitle>
        <DialogContent>
          <Typography variant="body2">
            Check your connection and try again. If SafeAscent was just updated, reload the page.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={this.props.onClose}>Close</Button>
          <Button onClick={() => window.location.reload()}>Reload page</Button>
          <Button variant="contained" onClick={this.retry}>
            Try again
          </Button>
        </DialogActions>
      </Dialog>
    );
  }
}
