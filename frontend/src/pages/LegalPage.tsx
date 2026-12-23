import { Fragment, useEffect, useMemo, type ReactNode } from 'react';
import {
  AppBar,
  Box,
  Container,
  Link,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Toolbar,
  Typography,
} from '@mui/material';
import { Terrain as TerrainIcon } from '@mui/icons-material';
import type { Block, Inline } from '../utils/markdown';
import { pageBlocks, pageTitle } from '../legal/pages';
import { PAGE_PATHS, localHref, safeHref, type PageKey } from '../routes';

const NAV: { page: PageKey; label: string }[] = [
  { page: 'terms', label: 'Terms of Use' },
  { page: 'privacy', label: 'Privacy Policy' },
  { page: 'data-licensing', label: 'Data licensing' },
  { page: 'how-scores-work', label: 'How scores work' },
];

const VISUALLY_HIDDEN = {
  position: 'absolute',
  width: 1,
  height: 1,
  p: 0,
  m: '-1px',
  overflow: 'hidden',
  clip: 'rect(0 0 0 0)',
  whiteSpace: 'nowrap',
  border: 0,
} as const;

function renderInline(nodes: Inline[]): ReactNode {
  return nodes.map((node, i) => {
    switch (node.kind) {
      case 'text':
        return <Fragment key={i}>{node.text}</Fragment>;
      case 'strong':
        return <strong key={i}>{renderInline(node.children)}</strong>;
      case 'em':
        return <em key={i}>{renderInline(node.children)}</em>;
      case 'code':
        return (
          <Box key={i} component="code" sx={{ fontFamily: 'monospace', fontSize: '0.9em' }}>
            {node.text}
          </Box>
        );
      case 'link': {
        const href = safeHref(localHref(node.href));
        if (!href) return <Fragment key={i}>{renderInline(node.children)}</Fragment>;
        const external = /^https?:\/\//.test(href);
        if (!external) {
          return (
            <Link key={i} href={href}>
              {renderInline(node.children)}
            </Link>
          );
        }
        return (
          <Link key={i} href={href} target="_blank" rel="noopener noreferrer">
            {renderInline(node.children)}
            <Box component="span" sx={VISUALLY_HIDDEN}>
              {' (opens in a new tab)'}
            </Box>
          </Link>
        );
      }
    }
  });
}

export function MarkdownInline({ nodes }: { nodes: Inline[] }) {
  return <>{renderInline(nodes)}</>;
}

function renderBlock(block: Block, key: number): ReactNode {
  switch (block.kind) {
    case 'heading': {
      const level = Math.min(block.level, 6) as 1 | 2 | 3 | 4 | 5 | 6;
      const variant = level === 1 ? 'h4' : level === 2 ? 'h5' : level === 3 ? 'h6' : 'subtitle1';
      return (
        <Typography key={key} variant={variant} component={`h${level}`} fontWeight={600} sx={{ mt: level === 1 ? 0 : 3, mb: 1.5 }}>
          {renderInline(block.children)}
        </Typography>
      );
    }
    case 'paragraph':
      return (
        <Typography key={key} variant="body1" paragraph>
          {renderInline(block.children)}
        </Typography>
      );
    case 'list':
      return (
        <Box key={key} component="ul" sx={{ pl: 3, mt: 0, mb: 2 }}>
          {block.items.map((item, i) => (
            <Typography key={i} component="li" variant="body1" sx={{ mb: 0.75 }}>
              {renderInline(item)}
            </Typography>
          ))}
        </Box>
      );
    case 'table':
      return (
        <TableContainer key={key} component={Paper} variant="outlined" sx={{ mb: 2 }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                {block.header.map((cell, i) => (
                  <TableCell key={i} sx={{ fontWeight: 600 }}>
                    {renderInline(cell)}
                  </TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              {block.rows.map((row, r) => (
                <TableRow key={r}>
                  {row.map((cell, i) => (
                    <TableCell key={i} sx={{ verticalAlign: 'top' }}>
                      {renderInline(cell)}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      );
    case 'quote':
      return (
        <Box
          key={key}
          component="blockquote"
          sx={{ m: 0, mb: 2, px: 2, pt: 1.5, pb: 0.25, borderLeft: 4, borderColor: 'warning.main', bgcolor: 'action.hover' }}
        >
          {block.blocks.map(renderBlock)}
        </Box>
      );
  }
}

export default function LegalPage({ page }: { page: PageKey }) {
  const blocks = useMemo(() => pageBlocks(page), [page]);
  const title = pageTitle(blocks);

  useEffect(() => {
    document.title = `${title} | SafeAscent`;
  }, [title]);

  return (
    <Box sx={{ minHeight: '100vh', display: 'flex', flexDirection: 'column' }}>
      <AppBar position="static" elevation={4}>
        <Toolbar>
          <TerrainIcon sx={{ mr: 2, fontSize: 32 }} />
          <Link href="/" color="inherit" underline="hover" variant="h5" fontWeight={600}>
            SafeAscent
          </Link>
        </Toolbar>
      </AppBar>
      <Container component="main" maxWidth="md" sx={{ py: { xs: 2, md: 4 }, flex: 1 }}>
        <Paper elevation={0} sx={{ p: { xs: 2, md: 4 }, border: 1, borderColor: 'divider' }}>
          {blocks.map(renderBlock)}
        </Paper>
      </Container>
      <Box
        component="footer"
        sx={{ py: 1.5, px: 2, textAlign: 'center', bgcolor: 'grey.900', color: 'grey.300', borderTop: 1, borderColor: 'divider' }}
      >
        <Box component="nav" aria-label="Site pages" sx={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'center', gap: 2 }}>
          <Link href="/" variant="caption">
            Map
          </Link>
          {NAV.map(({ page: p, label }) => (
            <Link key={p} href={PAGE_PATHS[p]} variant="caption" aria-current={p === page ? 'page' : undefined}>
              {label}
            </Link>
          ))}
        </Box>
      </Box>
    </Box>
  );
}
