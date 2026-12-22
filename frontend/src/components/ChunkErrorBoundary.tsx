import { Component, type ReactNode } from 'react';
import { Button, Dialog, DialogActions, DialogContent, DialogTitle, Typography } from '@mui/material';

type Props = { children: ReactNode; onRetry: () => void; onClose: () => void };
type State = { failed: boolean };

// A lazy chunk fails to load when the network drops or, after a deploy, when an open tab asks
// for the previous build's hashed file (404). Without this the whole app unmounts.
export default class ChunkErrorBoundary extends Component<Props, State> {
  state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  private retry = () => {
    this.setState({ failed: false });
    this.props.onRetry();
  };

  private close = () => {
    this.setState({ failed: false });
    this.props.onClose();
  };

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <Dialog open onClose={this.close} aria-labelledby="chunk-error-title">
        <DialogTitle id="chunk-error-title">Couldn&apos;t load route details</DialogTitle>
        <DialogContent>
          <Typography variant="body2">
            Check your connection and try again. If SafeAscent was just updated, reload the page.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={this.close}>Close</Button>
          <Button onClick={() => window.location.reload()}>Reload page</Button>
          <Button variant="contained" onClick={this.retry}>
            Try again
          </Button>
        </DialogActions>
      </Dialog>
    );
  }
}
